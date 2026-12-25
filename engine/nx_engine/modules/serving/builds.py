"""Builds: another form of a version, such as weights with 8 or 4 bits (SRV-8).

A build is a version of its own in the registry. It has the same checked safetensors files as its
original, and its settings say how the smaller file is made from them. So it needs its own tests
and its own release, like every version. The registry knows nothing special about it.

It is registered only after it has loaded and answered here. When anything goes wrong before
that, there is no new version, and the original was never touched.
"""

from __future__ import annotations

import contextvars
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from nx_engine.contracts.compute import Compute, ComputeError, Gpu, PackKind
from nx_engine.contracts.evaluation import Evaluation, EvaluationError, Subject
from nx_engine.contracts.projects import MeasuredSpeed, Projects
from nx_engine.contracts.registry import (
    Health,
    NewVersion,
    Registry,
    RegistryError,
    Version,
    VersionNotFoundError,
    VersionOrigin,
)
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import (
    Endpoint,
    Engine,
    ModelNotFoundError,
    ModelRef,
    NotEnoughMemoryError,
    NotSupportedError,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.core.errors import AppError
from nx_engine.modules.serving import sizes
from nx_engine.modules.serving.conversion import CancelledError
from nx_engine.modules.serving.forms import (
    BUILD_BITS,
    BUILD_SERVER,
    FORMS,
    Form,
    Forms,
    Known,
    Placed,
)
from nx_engine.modules.serving.sources import Sources

log = logging.getLogger(__name__)


def form_with(server: str, bits: int) -> Form:
    """Raises BuildError for one that does not exist, such as vLLM with 4 bits."""
    for form in FORMS:
        if form.engine.value == server and form.bits == bits:
            return form
    raise BuildError("The app cannot make this form.")


class BuildError(ServingError):
    code = "serving.build"
    status = 409
    next_step = "Choose another form."


class Trials(Protocol):
    """What of the controller a build needs. Nobody else sees a server that is on trial."""

    def try_out(self, ref: ModelRef, form: Form | None) -> Endpoint: ...
    def wait_until_ready(self, endpoint_id: str, timeout: None) -> Endpoint: ...
    def for_own_question(self, endpoint: Endpoint) -> Endpoint: ...
    def stop(self, endpoint_id: str, reason: str) -> Endpoint: ...
    def placed(self, endpoint_id: str) -> Placed | None: ...


type Check = Callable[[Endpoint], None]
"""Raises StartFailedError when the model does not answer well."""
type Measure = Callable[[Endpoint], float | None]
"""Tokens of one answer per second."""
type Submit = Callable[[Version, Form, bool], str]
"""Starts a job that calls `begin`, and returns its ID."""
type EngineFor = Callable[[sizes.Plan, Gpu | None], Engine]
"""The one that a version without a form gets here."""


class Step(StrEnum):
    """For the job. Each takes from seconds to minutes."""

    ORIGINAL = "Measuring the version as it is now"
    BUILD = "Making the build and loading it"
    TESTS = "Starting its tests"
    DONE = "Done"


@dataclass(slots=True, eq=False)
class Making:
    """One build that is being made."""

    original: Version
    form: Form
    with_tests: bool
    step: Step = Step.ORIGINAL
    endpoint_id: str | None = None
    is_cancelled: bool = False
    is_over: bool = False
    problem: ServingError | None = None
    version_id: str | None = None
    tests: tuple[str, ...] = ()
    no_tests: str | None = None
    """Why its tests did not start, although somebody asked for them."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Choice:
    """One form in which a version could run."""

    form: Form
    memory_bytes: int
    is_original: bool
    made: Known | None = None
    """The build with this form, when it is there already."""
    blocked: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Choices:
    original: Version
    known: Known | None
    """None: it was never loaded. Then its first load decides, and `is_original` says how."""
    choices: Sequence[Choice]
    has_tests: bool
    """Whether the original has a finished test that a build can repeat."""


@dataclass(slots=True, eq=False)
class _All:
    lock: threading.Lock = field(default_factory=threading.Lock)
    by_job: dict[str, Making] = field(default_factory=dict)


class Builds:
    def __init__(
        self,
        trials: Trials,
        forms: Forms,
        sources: Sources,
        *,
        versions: Callable[[], Registry],
        evaluation: Callable[[], Evaluation],
        projects: Callable[[], Projects],
        security: Callable[[], Security],
        compute: Callable[[], Compute],
        submit: Submit,
        engine_for: EngineFor,
        check: Check,
        measure: Measure,
        clock: Callable[[], datetime],
    ) -> None:
        self._trials = trials
        self._forms = forms
        self._sources = sources
        self._versions = versions
        self._evaluation = evaluation
        self._projects = projects
        self._security = security
        self._compute = compute
        self._submit = submit
        self._engine_for = engine_for
        self._check = check
        self._measure = measure
        self._clock = clock
        self._at_work = _All()

    # --- before ---

    def original_of(self, version_id: str) -> Version:
        """A build of a build is a build of the first version, because it has the same files."""
        try:
            version = self._versions().get(version_id)
            known = self._forms.known(version_id)
            if known and known.original_id != version_id:
                version = self._versions().get(known.original_id)
        except VersionNotFoundError as error:
            raise ModelNotFoundError(error.detail, next_step=error.next_step) from None
        return version

    def choices(self, version_id: str) -> Choices:
        original = self.original_of(version_id)
        known = self._forms.known(original.id)
        made = self._made(original.id)
        shape = self._sources.shape_of(original)
        report = self._compute().probe()
        machine, gpu = report.machine, report.chosen_gpu

        def plan(form: Form | None) -> tuple[sizes.Plan | None, ServingError | None]:
            try:
                only = form.precision if form else None
                return sizes.choose(shape, machine, gpu, only=only), None
            except NotEnoughMemoryError as error:
                return None, error

        own = known.form if known else None
        if own is None and (first := plan(None)[0]):
            own = Form(self._engine_for(first, gpu), first.precision)
        found = []
        for form in FORMS:
            planned, problem = plan(form)
            is_there = form == own or form in made
            if form.engine is Engine.VLLM:
                if planned is None or self._engine_for(planned, gpu) is not Engine.VLLM:
                    if not is_there:
                        continue  # Most computers can never do this, so nobody has to read it.
                    problem = NotSupportedError(
                        "This computer has no model server for GPU servers that fits this model.",
                        next_step="Install the add-on pack for GPU servers on a Linux computer "
                        "with an NVIDIA GPU.",
                    )
            elif problem is None:
                problem = self._needs_pack()
            found.append(
                Choice(
                    form=form,
                    memory_bytes=planned.bytes
                    if planned
                    else sizes.needed(shape, form.precision, sizes.context_of(shape), sizes.SLOTS),
                    is_original=form == own,
                    made=made.get(form),
                    blocked=problem.detail if problem else None,
                    next_step=problem.next_step if problem else None,
                )
            )
        return Choices(
            original=original,
            known=known,
            choices=found,
            has_tests=self._evaluation().gate(original.id).run_id is not None,
        )

    def _made(self, original_id: str) -> dict[Form, Known]:
        """The builds that are there. One whose files were deleted can be made again."""
        return {
            it.form: it
            for it in self._forms.family(original_id)
            if self._versions().get(it.version_id).health is not Health.DELETED
        }

    def _needs_pack(self) -> ServingError | None:
        try:
            self._compute().require_pack(PackKind.MODEL_SERVER)
        except ComputeError as error:
            return ServingError(error.detail, next_step=error.next_step)
        return None

    def make(self, version_id: str, form: Form, *, with_tests: bool) -> str:
        """Returns the ID of the job. What can be known before it starts is checked here."""
        choices = self.choices(version_id)
        original = choices.original
        self._projects().require_writable(original.line_id)
        chosen = next((it for it in choices.choices if it.form == form), None)
        if chosen is None:
            raise BuildError("This computer cannot make this form.")
        if chosen.is_original:
            raise BuildError(f"{original.name} has {form.text} already.")
        if chosen.made:
            name = self._versions().get(chosen.made.version_id).name
            raise BuildError(
                f"{name} is this build already.", next_step=f"Open {name} and look at its tests."
            )
        if chosen.blocked:
            raise BuildError(chosen.blocked, next_step=chosen.next_step)
        _check_origin(original)
        self._sources.find(ModelRef.version(original.id), Purpose.EVALUATION)
        return self._submit(original, form, with_tests)

    # --- the work of a job ---

    def begin(self, job_id: str, version_id: str, form: Form, *, with_tests: bool) -> None:
        making = Making(self.original_of(version_id), form, with_tests=with_tests)
        with self._at_work.lock:
            if job_id in self._at_work.by_job:
                return
            self._at_work.by_job[job_id] = making
        # Whoever asked for the job is also the one who made the version.
        who = contextvars.copy_context()
        threading.Thread(
            target=lambda: who.run(self._work, making), name="serving-build", daemon=True
        ).start()

    def look(self, job_id: str) -> Making | None:
        with self._at_work.lock:
            return self._at_work.by_job.get(job_id)

    def end(self, job_id: str) -> None:
        """The job is over, or the user has cancelled it. Its servers end."""
        with self._at_work.lock:
            making = self._at_work.by_job.pop(job_id, None)
            if making is None:
                return
            making.is_cancelled = True
            endpoint_id = making.endpoint_id
        if endpoint_id:
            self._stop(endpoint_id)

    def _work(self, making: Making) -> None:
        try:
            self._steps(making)
        except CancelledError:
            log.info("A build was cancelled.")
        except ServingError as error:
            making.problem = error
        except (RegistryError, AppError) as error:
            making.problem = ServingError(error.detail, next_step=error.next_step)
        except Exception:
            log.exception("A build could not be made.")
            making.problem = ServingError("Something went wrong.")
        finally:
            making.is_over = True

    def _steps(self, making: Making) -> None:
        original, ref = making.original, ModelRef.version(making.original.id)
        try:
            first, speed = self._try_out(making, ref, None)
        except (NotEnoughMemoryError, NotSupportedError, StartFailedError) as error:
            # It may need a larger computer. Then a smaller build is the way out.
            log.info("The original could not be measured: %s", error.detail)
        else:
            if first.form == making.form:
                raise BuildError(f"{original.name} has {making.form.text} already.")
            if speed:
                self._forms.measured(original.id, speed)
        making.step = Step.BUILD
        placed, speed = self._try_out(making, ref, making.form)
        making.step = Step.TESTS
        version = self._register(making, placed, speed)
        making.version_id = version.id
        if making.with_tests:
            making.tests, making.no_tests = self._start_tests(original, version)
        making.step = Step.DONE

    def _try_out(
        self, making: Making, ref: ModelRef, form: Form | None
    ) -> tuple[Placed, MeasuredSpeed | None]:
        """Load it once where nobody else sees it, ask it something, and end it again."""
        endpoint = self._trials.try_out(ref, form)
        with self._at_work.lock:
            making.endpoint_id = endpoint.id
            is_cancelled = making.is_cancelled
        try:
            if is_cancelled:
                raise CancelledError
            mine = self._trials.for_own_question(self._trials.wait_until_ready(endpoint.id, None))
            self._check(mine)
            tokens = self._measure(mine)
            placed = self._trials.placed(endpoint.id)
            if placed is None:
                raise StartFailedError("The model server ended during its trial.")
            speed = None
            if tokens is not None:
                speed = MeasuredSpeed(
                    tokens_per_second=tokens, device=placed.devices[0], measured_at=self._clock()
                )
            return placed, speed
        except ServingError:
            if making.is_cancelled:
                raise CancelledError from None
            raise
        finally:
            self._stop(endpoint.id)

    def _stop(self, endpoint_id: str) -> None:
        try:
            self._trials.stop(endpoint_id, "The trial is over.")
        except ServingError:
            log.warning("The server of a trial was gone already.")

    def _register(self, making: Making, placed: Placed, speed: MeasuredSpeed | None) -> Version:
        original, form = making.original, making.form
        if making.is_cancelled:
            raise CancelledError
        if there := self._made(original.id).get(form):
            return self._versions().get(there.version_id)  # The app was closed just after this.
        made = {f"build_{name}": value for name, value in placed.made.items()}
        before = sum(it.form == form for it in self._forms.family(original.id))
        version = self._versions().register(
            NewVersion(
                line_id=original.line_id,
                run_id=f"{original.id}-{form.key}" + (f"-{before + 1}" if before else ""),
                base=original.base,
                method=original.method,
                datasets=original.datasets,
                files=original.files,
                owner_name=original.owner_name,
                origin=original.origin,
                teachers=original.teachers,
                parent_version_id=original.id,
                settings={
                    **original.settings,
                    BUILD_SERVER: form.engine.value,
                    BUILD_BITS: form.bits,
                    "build_method": form.method,
                    **made,
                },
                precision=original.precision,
                trained_at=original.trained_at,
                note=original.note,
            )
        )
        self._forms.add_build(
            version, original.id, form, memory_bytes=placed.memory_bytes, speed=speed
        )
        self._security().audit.record(
            "serving.build_made",
            "model_version",
            version.id,
            {
                "original_version_id": original.id,
                "number": version.number,
                "bits": form.bits,
                "method": form.method,
                **made,
            },
            project_id=version.project_id,
        )
        return version

    def _start_tests(self, original: Version, build: Version) -> tuple[tuple[str, ...], str | None]:
        """The same tests as those that decided about the original, so that both can be
        compared case by case."""
        evaluation = self._evaluation()
        gate = evaluation.gate(original.id)
        wanted = [it for it in (gate.run_id, gate.safety_run_id, gate.general_run_id) if it]
        if not wanted:
            return (), f"{original.name} has no finished test that this build could repeat."
        started: list[str] = []
        problem = None
        for run_id in wanted:
            try:
                run = evaluation.get_run(run_id)
                started.append(
                    evaluation.run(
                        run.test_set_id,
                        Subject.version(build.id),
                        test_set_version=run.test_set_version,
                        include_blind=run.included_blind,
                        trigger=f"A build of {original.name}",
                        idempotency_key=f"{build.id}-{run_id}",
                    ).id
                )
            except EvaluationError as error:
                problem = f"{error.detail} {error.next_step}".strip()
        return tuple(started), problem


def _check_origin(original: Version) -> None:
    if original.origin is VersionOrigin.IMPORT:
        raise BuildError(
            f"{original.name} came from outside, and the app cannot sign a build of it as your "
            "own work.",
            next_step="Use the version as it is, or import a smaller one.",
        )
