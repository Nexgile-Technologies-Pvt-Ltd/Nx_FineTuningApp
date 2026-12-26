"""Copies of released versions at other places (SRV-9).

A copy holds the same checked files as the version here, and its digest is written down. It answers
through the door of this app, so the guardrails of the line count, and whoever asks never sees a
key of the place. The copy runs on when this app is closed, and costs money until it is removed.
"""

from __future__ import annotations

import contextvars
import logging
import secrets
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import func, select, update

from nx_engine.contracts import catalogue as models
from nx_engine.contracts.catalogue import Catalogue, LicenceClass
from nx_engine.contracts.cost import Activity, Cost, CostScope, GpuTime
from nx_engine.contracts.pricing import Money, Pricing
from nx_engine.contracts.projects import LineEvent, Projects, ProjectsError, Stage
from nx_engine.contracts.registry import Registry, Version, VersionOrigin
from nx_engine.contracts.security import (
    AuditCategory,
    AuditResult,
    SecretNotFoundError,
    Security,
    SecurityError,
)
from nx_engine.contracts.serving import (
    OUTSIDE_CHANGED_TOPIC,
    Endpoint,
    EndpointState,
    Engine,
    ModelRef,
    NotReleasedError,
    OutsideCopy,
    PlaceKind,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.conversion import Precision, Sessions, rank_and_alpha
from nx_engine.modules.serving.door import Door, Entrance
from nx_engine.modules.serving.forms import Forms
from nx_engine.modules.serving.health import is_sound
from nx_engine.modules.serving.lines import trigger_of
from nx_engine.modules.serving.models import OutsideRow
from nx_engine.modules.serving.outside import costs, rules
from nx_engine.modules.serving.outside.base import (
    Answer,
    Copy,
    Facts,
    Finding,
    PlaceError,
    PlaceRightsError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    SentFile,
    StoppedError,
    Target,
    digest_of,
)
from nx_engine.modules.serving.outside.calls import Outside
from nx_engine.modules.serving.outside.kubernetes import SERVER as KUBERNETES_SERVER
from nx_engine.modules.serving.outside.package import facts_of, package
from nx_engine.modules.serving.outside.places import Address, Place, Places, addresses
from nx_engine.modules.serving.outside.sagemaker import ENDPOINT as SAGEMAKER_ENDPOINT
from nx_engine.modules.serving.outside.settings import KubernetesSettings, SageMakerSettings
from nx_engine.modules.serving.outside.vllm_there import AT_ONCE, most_tokens
from nx_engine.modules.serving.sources import Sources
from nx_engine.modules.serving.turns import Turns

log = logging.getLogger(__name__)

FIRST_ANSWER_SECONDS = 1200.0
"""How long the first answer may take (proposed). The place has to load the model for it."""
ASK_AGAIN = 15.0
COUNT_EVERY = 15 * 60.0
"""Seconds until the ledger gets the next piece of time."""
FIRST_QUESTION = {
    "messages": [{"role": "user", "content": "Say hello."}],
    "max_tokens": 8,
    "temperature": 0,
    "logprobs": True,
}


class OutsideState(StrEnum):
    SENDING = "sending"
    READY = "ready"
    FAILED = "failed"
    """It never answered. Something of it can lie there, so it can be tried again or removed."""
    REMOVING = "removing"
    LEFT = "left"
    """It answers nobody any more, but the app could not remove everything."""
    REMOVED = "removed"
    """The app can do nothing more there. Something can be left that belongs to others, such as a
    log."""


class What(StrEnum):
    """What a job does with a copy."""

    SEND = "send"
    CHECK = "check"
    REMOVE = "remove"


class Step(StrEnum):
    LOOK = "Checking the version and the account"
    SEND = "Sending the files"
    START = "Waiting until the place has loaded the model"
    ASK = "Asking the first question"
    CHECK = "Comparing the digests"
    REMOVE = "Removing everything there"
    DONE = "Done"


class CopyNotFoundError(ServingError):
    code = "serving.copy_not_found"
    status = 404
    next_step = "Go back to the list of copies and choose one that is there."


class CopyUsedError(PlaceError):
    """The router sends it questions, and nobody has said that this may end."""

    code = "serving.copy_used"
    next_step = (
        "Change the policy or the agents that use it first. If you remove it anyway, their "
        "questions go to the next model that the policy allows, or fail."
    )


class CostUnknownError(ServingError):
    """Nobody knows what it costs there, and nobody has said that this is fine."""

    code = "serving.cost_unknown"
    next_step = "Enter the price in the price book, or confirm that you know what it costs."


@dataclass(frozen=True, slots=True, kw_only=True)
class Price:
    """Of one hour for one copy."""

    hourly: Money | None
    gpu: str
    path: str
    count: int
    reason: str = ""
    """Why it is not known."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Forecast:
    """What sending a version to a place would mean."""

    version: Version
    place: Place
    findings: Sequence[Finding]
    price: Price
    size: int
    files: int
    addresses: Sequence[Address]

    @property
    def is_possible(self) -> bool:
        return not any(it.stops for it in self.findings)


@dataclass(slots=True, eq=False)
class Working:
    copy_id: str
    what: What
    step: Step = Step.LOOK
    sent: int = 0
    size: int = 0
    copy: Copy | None = None
    after: Working | None = None
    """The work that this one has stopped."""
    is_cancelled: bool = False
    is_over: bool = False
    problem: ServingError | None = None

    @property
    def waits_for(self) -> str | None:
        return self.copy.waits_for if self.copy else None


@dataclass(slots=True, eq=False)
class _Open:
    """A copy that answers."""

    entrance: Entrance
    upstream: Outside
    target: Target


type OpenTarget = Callable[[Place], Target]
type Submit = Callable[[OutsideRow, str, What, str], str]
"""Starts a job that calls `begin`, and returns its ID. It gets the project and a title."""


class Guardrails(Protocol):
    def wait_until_ready(self, line_id: str) -> None: ...
    def look_soon(self) -> None: ...


class OutsideCopies:
    def __init__(
        self,
        door: Door,
        sources: Sources,
        forms: Forms,
        places: Places,
        open_target: OpenTarget,
        folder: Path,
        *,
        session: Sessions,
        read_session: Sessions,
        versions: Callable[[], Registry],
        catalogue: Callable[[], Catalogue],
        projects: Callable[[], Projects],
        security: Callable[[], Security],
        pricing: Callable[[], Pricing],
        cost: Callable[[], Cost],
        guardrails: Callable[[], Guardrails],
        gets_questions: Callable[[str], bool],
        served: Callable[[Endpoint], None],
        submit: Submit,
        publish: Callable[[str, dict[str, object]], None],
        clock: Callable[[], datetime],
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._door = door
        self._sources = sources
        self._forms = forms
        self.places = places
        self._open_target = open_target
        self._folder = folder
        self._session = session
        self._read_session = read_session
        self._versions = versions
        self._catalogue = catalogue
        self._projects = projects
        self._security = security
        self._pricing = pricing
        self._cost = cost
        self._guardrails = guardrails
        self._gets_questions = gets_questions
        self._served = served
        self._submit = submit
        self._publish = publish
        self._clock = clock
        self._pause = pause
        self._lock = threading.RLock()
        self._one_look = threading.RLock()
        self._one_count = threading.Lock()
        self._at_work: dict[str, Working] = {}
        self._opened: dict[str, _Open] = {}
        self._is_locked = False
        self._ending = threading.Event()
        self._windows = costs.Windows(clock, self._write_cost)

    # --- the app starts and ends ---

    def open(self) -> None:
        self.review()
        threading.Thread(target=self._keep_counting, name="serving-outside", daemon=True).start()

    def close(self) -> None:
        self._ending.set()
        with self._lock:
            opened, self._opened = list(self._opened.values()), {}
            for working in self._at_work.values():
                working.is_cancelled = True
        for it in opened:
            it.upstream.close()
            it.target.close()

    def _keep_counting(self) -> None:
        while True:
            try:
                self.count_costs()
            except Exception:
                log.exception("The cost of the copies at other places is not in the ledger yet.")
            if self._ending.wait(COUNT_EVERY):
                return

    # --- before ---

    def look(self, version_id: str, place_id: str) -> Forecast:
        """Quick, and nothing is sent. It says everything that speaks against it at once."""
        version, place = self._versions().get(version_id), self.places.get(place_id)
        findings = [*self._about_the_version(version), *self._about_the_licence(version)]
        facts: Facts | None = None
        try:
            settings = self._sources.adapter_settings(version)
            rank = rank_and_alpha(settings)[0] if settings is not None else None
            facts = facts_of(version, self._sources, rank=rank)
        except (ServingError, AppError) as error:
            findings.append(Finding(text=error.detail, next_step=error.next_step or "Try again."))
        else:
            findings += self._about_the_place(place, facts)
        files = self._sources.files_of(version) if facts else ()
        return Forecast(
            version=version,
            place=place,
            findings=findings,
            price=self.price(place),
            size=sum(it.size for it in files)
            + sum(it.size_bytes for it in version.files if version.is_adapter),
            files=len(files),
            addresses=addresses(place.settings),
        )

    def _about_the_version(self, version: Version) -> Generator[Finding]:
        check = self._versions().can_serve(version.id)
        next_step = check.next_step or NotReleasedError.next_step
        for reason in check.reasons if not check.allowed else ():
            yield Finding(text=reason, next_step=next_step)
        known = self._forms.known(version.id)
        if version.origin is VersionOrigin.BUILD:
            form = f" with {known.form.text}" if known else ""
            yield Finding(
                text=f"{version.name} is a smaller build{form} for this app. Other places get the "
                "weights with 16 bits.",
                next_step="Send its original instead. It has its own tests and its own release.",
            )
        elif known and (
            known.form.precision is not Precision.FULL or known.form.engine is not Engine.VLLM
        ):
            yield Finding(
                text=f"The tests of {version.name} ran here with {known.form.text}. There it runs "
                "with 16 bits on vLLM, so a few answers can differ.",
                next_step="Try it out there with some questions before real users ask it.",
                stops=False,
            )

    def _about_the_licence(self, version: Version) -> Generator[Finding]:
        """Only a licence without conditions lets the weights travel, as for an export."""
        catalogue = self._catalogue()
        answer = catalogue.licence_check(
            version.id,
            models.Purpose.BASE,
            project_id=version.project_id,
            line_id=version.line_id,
            only_look=True,
        )
        if not answer.allowed:
            yield Finding(text=answer.reason, next_step=answer.next_step, link=answer.terms_url)
            return
        try:
            chain = catalogue.licence_chain(version.base.model_id)
        except models.CatalogueError as error:
            yield Finding(text=error.detail, next_step=error.next_step)
            return
        for step in chain:
            licence = step.weights_licence
            if licence is None or licence.licence_class is LicenceClass.UNKNOWN:
                yield Finding(
                    text=f"Nobody knows whether the licence of {step.model_name} allows another "
                    "company to host its weights.",
                    next_step="Serve this version here, or read the licence and add it to the "
                    "catalogue.",
                    link=licence.url if licence else None,
                )
            elif licence.licence_class is not LicenceClass.PERMISSIVE:
                yield Finding(
                    text=f"The licence of {step.model_name}, {licence.name}, has conditions for "
                    "passing its weights on. The app sends only weights without such conditions.",
                    next_step="Serve this version here, or train on a base model with an open "
                    "licence.",
                    link=licence.url,
                )

    def _about_the_place(self, place: Place, facts: Facts) -> Generator[Finding]:
        try:
            self._security().residency.check(place.region, f"The place “{place.name}”")
        except SecurityError as error:
            yield Finding(text=error.detail, next_step=error.next_step or "Choose another place.")
        settings = place.settings
        if isinstance(settings, SageMakerSettings):
            version, own = rules.VLLM_IN_SAGEMAKER, settings.image is not None
            yield from rules.for_vllm(facts, version, own_image=own)
        elif isinstance(settings, KubernetesSettings):
            own = settings.image != type(settings).model_fields["image"].default
            yield from rules.for_vllm(facts, rules.VLLM_IN_CLUSTER, own_image=own)
        else:
            yield from rules.for_bedrock(facts, place.region)

    def try_place(self, place_id: str) -> Sequence[str]:
        """Sign in there. Returns the permissions that the account lacks."""
        target = self._open_target(self.places.get(place_id))
        try:
            return target.missing_rights()
        finally:
            target.close()

    def price(self, place: Place) -> Price:
        found = self._pricing().gpu_price(place.gpu, place.price_path, self._clock())
        hourly = None
        if found.price is not None:
            each = found.price.hourly
            hourly = Money(each.micros * place.gpus, each.currency)
        return Price(
            hourly=hourly,
            gpu=place.gpu,
            path=place.price_path,
            count=place.gpus,
            reason="" if hourly else found.reason,
        )

    # --- what a person asks for ---

    def send(self, version_id: str, place_id: str, *, cost_is_fine: bool = False) -> str:
        """Start a job that sends a released version. Returns the ID of the copy."""
        forecast = self.look(version_id, place_id)
        version, place = forecast.version, forecast.place
        self._projects().require_writable(version.line_id)
        if any(
            row.version_id == version_id and row.place_id == place_id and row.removed_at is None
            for row in self.rows(version.line_id)
        ):
            raise PlaceError(
                f"A copy of {version.name} is at “{place.name}” already.",
                next_step="Look at this copy. You can try it again or remove it there.",
            )
        self._refuse(forecast)
        self._may_spend(version, forecast.price, cost_is_fine=cost_is_fine)
        actor = self._security().identity.current()
        copy_id = new_id()
        row = OutsideRow(
            id=copy_id,
            line_id=version.line_id,
            version_id=version.id,
            place_id=place.id,
            place_kind=place.kind.value,
            place_name=place.name,
            region=place.region,
            name=f"nx-{copy_id.replace('-', '')[-16:]}",
            state=OutsideState.SENDING.value,
            digest=None,
            facts={},
            files=[],
            things={},
            notes={},
            gpu=place.gpu,
            price_path=place.price_path,
            units=place.gpus,
            cost_confirmed_by=actor.id if forecast.price.hourly is None else None,
            sent_by=actor.id,
            created_at=self._clock(),
            left=[],
        )
        with self._session() as session:
            session.add(row)
            session.flush()
            self._record("serving.outside_sent", row, version, AuditResult.STARTED, session=session)
            title = f"Send {version.name} to {place.name}"
            self._submit(row, version.project_id, What.SEND, title)
        self._tell(version.line_id)
        return copy_id

    def _refuse(self, forecast: Forecast) -> None:
        for finding in forecast.findings:
            if not finding.stops:
                continue
            link = f" The rule: {finding.link}" if finding.link else ""
            raise RefusedThereError(finding.text, next_step=finding.next_step + link)

    def _may_spend(self, version: Version, price: Price, *, cost_is_fine: bool) -> None:
        if price.hourly is None:
            if not cost_is_fine:
                raise CostUnknownError(
                    f"Nobody knows what this costs. The price book has no price for “{price.gpu}” "
                    f"by {price.path}."
                )
            return
        scope = CostScope(
            activity=Activity.SERVING, project_id=version.project_id, line_id=version.line_id
        )
        decision = self._cost().check_budget(scope, price.hourly)
        if not decision.allowed:
            raise ServingError(
                f"The budget does not allow this. {decision.reason}".strip(),
                next_step=decision.next_step or "Look at the budgets of this project.",
            )

    def again(self, copy_id: str) -> str:
        """Try a copy again that did not get ready. Files that have arrived stay there."""
        row = self._row(copy_id)
        self._projects().require_writable(row.line_id)
        if row.state != OutsideState.FAILED:
            raise PlaceError(
                "This copy did not fail.", next_step="Load the page again to see its state."
            )
        self._refuse(self.look(row.version_id, row.place_id))
        return self._start(row, What.SEND, OutsideState.SENDING)

    def check(self, copy_id: str) -> str:
        """Start a job that compares the digests there with those of the version."""
        row = self._row(copy_id)
        self._not_at_work(copy_id)
        if row.state != OutsideState.READY:
            raise PlaceError(
                "Only a copy that is ready can be checked.",
                next_step="Try it again, or remove it.",
            )
        return self._start(row, What.CHECK, OutsideState.READY)

    def remove(self, copy_id: str, *, even_if_used: bool = False) -> str:
        """Start a job that takes everything away there. It answers nobody from now on."""
        row = self._row(copy_id)
        if row.state in (OutsideState.SENDING, OutsideState.REMOVING):
            raise _at_work_now("Cancel the job first, then remove the copy.")
        if row.state == OutsideState.REMOVED:
            raise PlaceError(
                "This copy was removed already.", next_step="Load the page again to see it."
            )
        with self._lock:
            is_open = copy_id in self._opened
        if is_open and not even_if_used and self._gets_questions(copy_id):
            raise CopyUsedError("Agents still use this copy.")
        return self._start(row, What.REMOVE, OutsideState.REMOVING)

    def dismiss(self, copy_id: str) -> OutsideRow:
        """A person says that nothing is left there, or that they look after it."""
        row = self._row(copy_id)
        if row.state not in (OutsideState.LEFT, OutsideState.FAILED):
            raise PlaceError(
                "This copy can be removed by the app.", next_step="Choose “Remove” instead."
            )
        unknown = ["Everything that this copy had there. The app has not removed it."]
        left = row.left or (unknown if row.files or row.things else [])
        row = self._change(
            copy_id,
            state=OutsideState.REMOVED.value,
            removed_at=self._clock(),
            counted_until=None,
            left=left,
        )
        version = self._versions().get(row.version_id)
        self._security().secrets.delete(_key_name(row.id))
        more = {"by_hand": True, "left": len(left)}
        self._record("serving.outside_removed", row, version, AuditResult.SUCCEEDED, **more)
        self._tell(row.line_id)
        return row

    def _not_at_work(self, copy_id: str) -> None:
        if self._busy(copy_id) is not None:
            raise _at_work_now("Wait until the job has ended.")

    def _start(self, row: OutsideRow, what: What, state: OutsideState) -> str:
        words = {What.SEND: "Send", What.CHECK: "Check", What.REMOVE: "Remove"}[what]
        way = {What.SEND: "to", What.CHECK: "at", What.REMOVE: "from"}[what]
        version = self._versions().get(row.version_id)
        title = f"{words} {version.name} {way} {row.place_name}"
        with self._session() as session:
            session.execute(
                update(OutsideRow)
                .where(OutsideRow.id == row.id)
                .values(state=state.value, reason=None, next_step=None)
            )
            job_id = self._submit(row, version.project_id, what, title)
        if what is What.REMOVE:
            self._shut(row.id, "This copy is being removed.")
        self._tell(row.line_id)
        return job_id

    # --- the work of a job ---

    def begin(self, copy_id: str, what: What) -> None:
        with self._lock:
            before = self._at_work.get(copy_id)
            if before is not None and not before.is_over:
                if before.what is what and not before.is_cancelled:
                    return
                before.is_cancelled = True
            working = Working(copy_id, what, after=before)
            self._at_work[copy_id] = working
        # Whoever asked for the job is also the one who sends or removes.
        who = contextvars.copy_context()
        threading.Thread(
            target=lambda: who.run(self._work, working), name="serving-sends", daemon=True
        ).start()

    def look_at(self, copy_id: str, what: What | None = None) -> Working | None:
        """What happens with a copy now, or happened last. With `what`, only this kind of work."""
        with self._lock:
            working = self._at_work.get(copy_id)
        return working if working and what in (None, working.what) else None

    def _busy(self, copy_id: str) -> What | None:
        working = self.look_at(copy_id)
        return None if working is None or working.is_over else working.what

    def end(self, copy_id: str, what: What) -> None:
        """The job is over, or the user has cancelled it."""
        self.pause(copy_id, what)
        row = self._row(copy_id)
        half_done = {What.SEND: OutsideState.SENDING, What.REMOVE: OutsideState.REMOVING}
        if row.state == half_done.get(what):
            self._failed(
                copy_id,
                PlaceError(
                    "The job was cancelled. What has arrived there is still there.",
                    next_step="Try it again, or remove this copy.",
                ),
            )

    def pause(self, copy_id: str, what: What) -> None:
        """The app closes. The job goes on when it is back."""
        with self._lock:
            working = self._at_work.get(copy_id)
            if working is not None and working.what is what:
                working.is_cancelled = True
                del self._at_work[copy_id]

    def _work(self, working: Working) -> None:
        do = {What.SEND: self._send, What.CHECK: self._check, What.REMOVE: self._remove}
        try:
            while working.after is not None and not working.after.is_over:
                self._pause(0.1)
            working.after = None
            if working.is_cancelled:
                raise StoppedError
            row = self._row(working.copy_id)
            target = self._open_target(self.places.get(row.place_id))
            try:
                do[working.what](working, row, target)
            finally:
                target.close()
            working.step = Step.DONE
        except StoppedError:
            log.info("Work on a copy at another place was stopped.")
        except Exception as error:
            working.problem = _as_serving_error(error)
            if not working.is_cancelled and working.what is not What.CHECK:
                self._failed(working.copy_id, working.problem)
        finally:
            working.is_over = True

    def _send(self, working: Working, row: OutsideRow, target: Target) -> None:
        forecast = self.look(row.version_id, row.place_id)
        self._refuse(forecast)
        if missing := target.missing_rights():
            names = ", ".join(f"“{it}”" for it in missing)
            raise PlaceRightsError(
                f"The account at “{row.place_name}” lacks the permission {names}."
                if len(missing) == 1
                else f"The account at “{row.place_name}” lacks these permissions: {names}.",
                permission=missing[0],
                next_step="Ask the administrator there to add it, then try again.",
            )
        version = forecast.version
        source = self._sources.find(ModelRef.version(version.id), Purpose.PRODUCTION)
        with package(version, self._sources, source.adapter, self._folder) as files:
            rank = rank_and_alpha(source.adapter.config)[0] if source.adapter else None
            facts = facts_of(version, self._sources, rank=rank)
            digest = digest_of(files)
            copy = self._as_copy(row, facts)
            working.copy = copy
            working.size = sum(it.size for it in files)
            self._change(row.id, digest=digest, facts=_facts_for_the_row(facts))
            working.step = Step.SEND

            def sent(size: int) -> None:
                working.sent += size

            target.send(copy, files, sent, lambda: working.is_cancelled)
        working.step = Step.START
        if row.place_kind != PlaceKind.BEDROCK:
            self._change(row.id, counted_until=row.counted_until or self._clock())
        target.start(copy, lambda: working.is_cancelled)
        working.step = Step.ASK
        self._ask_first(copy, target, working)
        if digest_of(copy.files.values()) != digest:
            raise PlaceError("Not all files have arrived there.")
        self._guardrails().wait_until_ready(row.line_id)
        now = self._clock()
        with self._lock:
            if working.is_cancelled:
                raise StoppedError
            self._change(
                row.id, state=OutsideState.READY.value, ready_at=now, checked_at=now, differences=[]
            )
        row = self._row(row.id)
        self._record("serving.outside_sent", row, version, AuditResult.SUCCEEDED)
        self._log(row, f"{version.name} also answers at {row.place_name} ({row.region}).")
        self.review()

    def _ask_first(self, copy: Copy, target: Target, working: Working) -> None:
        """Nobody reads the answer. It shows that the model works, and warms it up."""
        until = time.monotonic() + FIRST_ANSWER_SECONDS
        operation = "v1/chat/completions"  # llm: a check of the copy, not a use of the model
        question = Question(operation=operation, body=FIRST_QUESTION, in_pieces=False)
        while True:
            try:
                with target.ask(copy, question) as answer:
                    status, data = answer.status, b"".join(answer.pieces())
                if status < 500:
                    break
                problem: ServingError = PlaceUnreachableError(
                    f"The model there answered with the error {status}."
                )
            except PlaceUnreachableError as error:
                problem = error
            copy.waits_for = problem.detail
            if working.is_cancelled:
                raise StoppedError
            if time.monotonic() > until:
                raise problem
            self._pause(ASK_AGAIN)
        copy.waits_for = None
        if status != 200:
            said = data[:300].decode("utf-8", "replace")
            raise StartFailedError(
                f"The model there answered a short question with the error {status}: {said}",
                next_step="Look at the log of the model server at the place, then try again.",
            )
        if not is_sound(data):
            raise StartFailedError(
                "The model there calculates with broken numbers, so its answers are worthless.",
                next_step="Remove this copy.",
            )

    def _check(self, working: Working, row: OutsideRow, target: Target) -> None:
        working.step = Step.CHECK
        copy = self._as_copy(row)
        working.copy = copy
        found = list(target.differences(copy, lambda: working.is_cancelled))
        self._change(row.id, differences=found, checked_at=self._clock())
        version = self._versions().get(row.version_id)
        result = AuditResult.FAILED if found else AuditResult.SUCCEEDED
        self._record("serving.outside_checked", row, version, result, differences=len(found))
        if found:
            self._log(row, f"The copy of {version.name} at {row.place_name} was changed there.")
        self.review()

    def _remove(self, working: Working, row: OutsideRow, target: Target) -> None:
        working.step = Step.REMOVE
        self._shut(row.id, "This copy was removed.")
        copy = self._as_copy(row)
        working.copy = copy
        left = list(target.remove(copy))
        is_over = not copy.files and not copy.things
        state = OutsideState.REMOVED if is_over else OutsideState.LEFT
        self._count(row.id)
        row = self._change(
            row.id,
            state=state.value,
            removed_at=self._clock() if is_over else None,
            left=left,
            reason=None,
            next_step=None,
        )
        version = self._versions().get(row.version_id)
        result = AuditResult.SUCCEEDED if is_over else AuditResult.FAILED
        self._record("serving.outside_removed", row, version, result, left=len(left))
        if is_over:
            self._security().secrets.delete(_key_name(row.id))
            self._log(row, f"The copy of {version.name} at {row.place_name} was removed.")
        self._tell(row.line_id)

    def _failed(self, copy_id: str, error: ServingError) -> None:
        self._count(copy_id)
        row = self._change(
            copy_id,
            state=OutsideState.FAILED.value,
            reason=self._security().secrets.mask(error.detail),
            next_step=error.next_step,
        )
        self._tell(row.line_id)

    # --- the door ---

    def review(self) -> None:
        """Open the way to each copy that may answer now, and close it to the others."""
        changed = set()
        with self._one_look:
            for row in self.rows():
                if row.state != OutsideState.READY:
                    continue
                reason = self._why_closed(row)
                if reason is not None:
                    is_new = self._shut(row.id, reason)
                elif is_new := row.id not in self._opened:
                    try:
                        self._let_in(row)
                    except Exception as error:
                        log.warning("A copy at another place cannot answer: %r", type(error))
                        continue
                if is_new:
                    changed.add(row.line_id)
        for line_id in changed:
            self._tell(line_id)

    def reopen(self, place_id: str) -> None:
        """The account of this place has changed."""
        for row in self.rows():
            if row.place_id == place_id:
                self._shut(row.id, "The account of this place has changed.")
        self.review()

    def closed_because(self, row: OutsideRow) -> str | None:
        """Why a copy that is ready there gets no questions. None when it answers."""
        with self._lock:
            is_open = row.id in self._opened
        return None if is_open else self._why_closed(row) or "The place cannot be used now."

    def _why_closed(self, row: OutsideRow) -> str | None:
        if self._is_locked:
            return "The key of this server is locked."
        if row.differences:
            return "Somebody has changed the files of this copy at the place."
        check = self._versions().can_serve(row.version_id)
        if not check.allowed:
            return " ".join(check.reasons) or "This version is not released any more."
        return None

    def _let_in(self, row: OutsideRow) -> None:
        target = self._open_target(self.places.get(row.place_id))
        upstream = Outside(partial(self._ask, row, self._as_copy(row), target), AT_ONCE)
        with self._lock:
            entrance = Entrance(row.id, row.version_id, live=(row.line_id, row.version_id))
            self._opened[row.id] = _Open(entrance, upstream, target)
        self._door.open(entrance)
        self._door.lead_to(entrance, Turns(upstream), None)
        self._served(self._endpoint(row))
        self._guardrails().look_soon()

    def _ask(
        self, row: OutsideRow, copy: Copy, target: Target, question: Question
    ) -> AbstractContextManager[Answer]:
        if row.place_kind == PlaceKind.BEDROCK:
            self._windows.asked(row)
        return target.ask(copy, question)

    def _shut(self, copy_id: str, reason: str) -> bool:
        with self._lock:
            found = self._opened.pop(copy_id, None)
        if found is None:
            return False
        self._door.close(found.entrance, reason)
        found.upstream.close()
        found.target.close()
        self._guardrails().look_soon()
        return True

    def lock(self, is_locked: bool) -> None:
        """The customer took the key of the team server back, or gave it again (NFR-11)."""
        self._is_locked = is_locked
        self.review()

    def files_deleted(self, version_id: str) -> None:
        """No copy of deleted weights stays, wherever it is."""
        for row in self.rows():
            if row.version_id != version_id or row.state == OutsideState.REMOVED:
                continue
            if row.state != OutsideState.REMOVING:
                self._start(row, What.REMOVE, OutsideState.REMOVING)

    # --- for the router ---

    def copies(self, line_id: str | None = None) -> list[OutsideCopy]:
        return [
            OutsideCopy(
                id=row.id,
                endpoint=self._endpoint(row),
                place=PlaceKind(row.place_kind),
                place_name=row.place_name,
                region=row.region,
                gpu=row.gpu,
                price_path=row.price_path,
            )
            for row in self.rows(line_id)
            if row.state == OutsideState.READY
        ]

    def live(self) -> dict[str, str]:
        """The versions that answer at another place, each with its line."""
        with self._lock:
            opened = [it.entrance.live for it in self._opened.values()]
        return {version_id: line_id for line_id, version_id in filter(None, opened)}

    def _endpoint(self, row: OutsideRow) -> Endpoint:
        with self._lock:
            opened = self._opened.get(row.id)
        reason = None if opened else self.closed_because(row)
        is_vllm = row.place_kind != PlaceKind.BEDROCK
        return Endpoint(
            id=row.id,
            model=ModelRef.version(row.version_id),
            purpose=Purpose.PRODUCTION,
            engine=Engine.VLLM if is_vllm else Engine.OTHER,
            state=EndpointState.READY if opened else EndpointState.STOPPED,
            base_url=self._door.address(row.id) if opened else "",
            model_name=row.version_id,
            api_key=opened.entrance.key if opened else "",
            created_at=row.created_at,
            ready_at=row.ready_at,
            line_id=row.line_id,
            context_tokens=most_tokens(_facts(row)),
            precision=Precision.FULL.value,
            reason=reason,
            next_step=None if opened else "Look at the copies at other places.",
        )

    # --- costs ---

    def count_costs(self) -> None:
        for row in self.rows():
            if row.counted_until is not None:
                self._count(row.id)

    def _count(self, copy_id: str) -> None:
        """What a computer there has cost until now. It ends when the computer is gone."""
        with self._one_count:
            row = self._row(copy_id)
            until = costs.hours(row, self._clock(), self._write_cost)
            costs_more = bool({SAGEMAKER_ENDPOINT, KUBERNETES_SERVER} & row.things.keys())
            self._change(copy_id, counted_until=until if costs_more else None)

    def _write_cost(self, time_: GpuTime) -> None:
        self._cost().record_gpu_time(time_)

    # --- the rows ---

    def rows(self, line_id: str | None = None) -> list[OutsideRow]:
        """The newest first."""
        query = select(OutsideRow).order_by(OutsideRow.created_at.desc(), OutsideRow.id.desc())
        if line_id is not None:
            query = query.where(OutsideRow.line_id == line_id)
        with self._read_session() as session:
            found = list(session.scalars(query))
            session.expunge_all()
        return found

    def _row(self, copy_id: str) -> OutsideRow:
        with self._read_session() as session:
            row = session.get(OutsideRow, copy_id)
            if row is None:
                raise CopyNotFoundError("This copy is not in the list any more.")
            session.expunge(row)
        return row

    def row(self, copy_id: str) -> OutsideRow:
        return self._row(copy_id)

    def _change(self, copy_id: str, **values: Any) -> OutsideRow:
        with self._session() as session:
            row = session.get(OutsideRow, copy_id)
            if row is None:
                raise CopyNotFoundError("This copy is not in the list any more.")
            for name, value in values.items():
                setattr(row, name, value)
            session.flush()
            session.expunge(row)
        return row

    def _as_copy(self, row: OutsideRow, facts: Facts | None = None) -> Copy:
        copy = Copy(
            id=row.id,
            name=row.name,
            version_id=row.version_id,
            facts=facts or _facts(row),
            files={it["name"]: SentFile(**it) for it in row.files},
            things=dict(row.things),
            notes=dict(row.notes),
            key=self._key(row) if row.place_kind == PlaceKind.KUBERNETES else "",
        )
        copy.save = lambda: self._save(copy)
        return copy

    def _key(self, row: OutsideRow) -> str:
        """Between this app and its programs in a cluster."""
        store, name = self._security().secrets, _key_name(row.id)
        try:
            return store.get(name).reveal()
        except SecretNotFoundError:
            key = secrets.token_urlsafe(32)
            store.put(name, key, label=f"Key of a copy at “{row.place_name}”")
            return key

    def _save(self, copy: Copy) -> None:
        self._change(
            copy.id,
            files=[asdict(it) for it in copy.files.values()],
            things=dict(copy.things),
            notes=dict(copy.notes),
        )

    def count(self, line_id: str) -> tuple[int, int]:
        """How many entries a line has, and how many of them are still there."""
        with self._read_session() as session:
            every = (
                select(func.count()).select_from(OutsideRow).where(OutsideRow.line_id == line_id)
            )
            there = every.where(OutsideRow.removed_at.is_(None))
            return session.scalar(every) or 0, session.scalar(there) or 0

    # --- telling others ---

    def _tell(self, line_id: str) -> None:
        self._publish(OUTSIDE_CHANGED_TOPIC, {"line_id": line_id})

    def _record(
        self,
        action: str,
        row: OutsideRow,
        version: Version,
        result: AuditResult,
        *,
        session: Any = None,
        **more: int,
    ) -> None:
        self._security().audit.record(
            action,
            "outside_copy",
            row.id,
            {
                "version_id": row.version_id,
                "digest": row.digest,
                "place": row.place_kind,
                "place_name": row.place_name,
                "region": row.region,
                "cost_is_known": row.cost_confirmed_by is None,
                **more,
            },
            category=AuditCategory.DEPLOYMENT,
            result=result,
            project_id=version.project_id,
            session=session,
        )

    def _log(self, row: OutsideRow, summary: str) -> None:
        trigger = trigger_of(self._security().identity.current())
        event = LineEvent(stage=Stage.SERVE, summary=summary, trigger=trigger)
        try:
            self._projects().log(row.line_id, event)
        except (ProjectsError, AppError) as error:
            log.warning("The run log did not take an entry: %s", type(error).__name__)


def _at_work_now(next_step: str) -> PlaceError:
    return PlaceError("A job works on this copy now.", next_step=next_step)


def _key_name(copy_id: str) -> str:
    return f"serving/{copy_id}/key"


def _facts_for_the_row(facts: Facts) -> dict[str, Any]:
    """Without the whole `config.json`, which nobody needs after the check."""
    found = asdict(facts)
    del found["config"]
    return found


def _facts(row: OutsideRow) -> Facts:
    return Facts(
        **{"architecture": "", "is_adapter": False, "weights_bytes": 0, **row.facts}, config={}
    )


def _as_serving_error(error: Exception) -> ServingError:
    if isinstance(error, ServingError):
        return error
    if isinstance(error, AppError) or hasattr(error, "detail"):
        return ServingError(str(error.detail), next_step=getattr(error, "next_step", None))
    log.error("Something unexpected at another place.", exc_info=error)
    return ServingError("Something went wrong.")
