"""A stand-in for the `catalogue` module, with made-up models.

ALL DATA IN THIS FILE IS MADE UP. No model, publisher, licence or number here is real, and
every name starts with "Sample". Use it to build and test your module before the real one:

    from nx_engine.fakes.catalogue import OPEN_TEACHER_ID, FakeCatalogue

    decision = FakeCatalogue().licence_check(OPEN_TEACHER_ID, Purpose.TEACHER)

`FakeCatalogue(models)` takes your own entries, `block(...)` blocks one, and `approve(...)`
unlocks a restricted teacher, for every line or for one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from pathlib import Path

from nx_engine.contracts.catalogue import (
    CatalogueError,
    DecisionCode,
    Fact,
    FetchEstimate,
    Licence,
    LicenceClass,
    LicenceCondition,
    LicenceDecision,
    LicenceStep,
    LocalModel,
    ModelEntry,
    ModelGap,
    ModelIncompleteError,
    ModelKind,
    ModelNotOnThisComputerError,
    Purpose,
    RunsHere,
    RunsHereAnswer,
    UnknownModelError,
)
from nx_engine.contracts.registry import weights_digest

#: Open weights with a permissive licence. Allowed for every purpose.
OPEN_TEACHER_ID = "sample-open-teacher"
#: The smaller student of the same family. Allowed for every purpose.
OPEN_STUDENT_ID = "sample-open-student"
#: A second small model with another tokenizer and licence.
OTHER_STUDENT_ID = "sample-other-student"
#: A hosted model whose terms limit training on its output. Locked as teacher.
LOCKED_TEACHER_ID = "sample-locked-teacher"
#: Its licence has a revenue limit that the user has to confirm.
CONDITIONAL_ID = "sample-conditional"
#: Nobody could find out its terms. Always refused.
UNKNOWN_TERMS_ID = "sample-unknown-terms"

_READ_ON = date(2026, 12, 1)
_LINK = "https://example.com/sample"


def _fact[T](value: T | None) -> Fact[T]:
    return Fact(value=value, source_url=_LINK, read_on=_READ_ON)


def make_licence(
    name: str = "Sample-Permissive-1.0",
    licence_class: LicenceClass = LicenceClass.PERMISSIVE,
    conditions: tuple[LicenceCondition, ...] = (),
) -> Licence:
    """A made-up licence."""
    return Licence(
        name=name,
        licence_class=licence_class,
        version="sample-1",
        url=f"{_LINK}/licence",
        read_on=_READ_ON,
        conditions=conditions,
    )


def make_model(
    model_id: str,
    *,
    name: str | None = None,
    kind: ModelKind = ModelKind.OPEN_WEIGHTS,
    licence: Licence | None = None,
    known_terms: bool = True,
    parameters: int | None = 8_000_000_000,
    context_length: int | None = 32_768,
    base_model_id: str | None = None,
) -> ModelEntry:
    """A made-up model for your own tests."""
    return ModelEntry(
        id=model_id,
        name=name or f"Sample {model_id}",
        kind=kind,
        provider="sample" if kind is ModelKind.HOSTED else None,
        publisher=_fact("Sample Publisher"),
        origin_country=_fact("XX"),
        parameters=_fact(parameters),
        active_parameters=_fact(parameters),
        context_length=_fact(context_length),
        download_bytes=_fact(None if parameters is None else parameters * 2),
        weights_licence=(licence or make_licence()) if known_terms else None,
        repository=f"sample/{model_id}",
        revision="0" * 40,
        base_model_id=base_model_id,
        sample_data=True,
    )


def sample_models() -> tuple[ModelEntry, ...]:
    return (
        make_model(OPEN_TEACHER_ID, name="Sample Open Teacher 30B", parameters=30_000_000_000),
        make_model(OPEN_STUDENT_ID, name="Sample Open Student 4B", parameters=4_000_000_000),
        make_model(
            OTHER_STUDENT_ID,
            name="Sample Other Student 3B",
            parameters=3_000_000_000,
            licence=make_licence("Sample-Other-1.0"),
        ),
        make_model(
            LOCKED_TEACHER_ID,
            name="Sample Locked Teacher",
            kind=ModelKind.HOSTED,
            parameters=None,
            context_length=200_000,
            licence=make_licence("Sample service terms", LicenceClass.RESTRICTED),
        ),
        make_model(
            CONDITIONAL_ID,
            name="Sample Conditional 12B",
            parameters=12_000_000_000,
            licence=make_licence(
                "Sample-Conditional-1.0",
                LicenceClass.CONDITIONAL,
                (
                    LicenceCondition(
                        id="sample-revenue-limit",
                        text="Your company earns less than the made-up limit.",
                        source_url=f"{_LINK}/licence",
                    ),
                ),
            ),
        ),
        make_model(UNKNOWN_TERMS_ID, name="Sample Unknown Terms 7B", known_terms=False),
    )


class FakeCatalogue:
    """Follows the same rules as the real gate, in memory."""

    is_fake = True

    def __init__(self, models: Iterable[ModelEntry] | None = None) -> None:
        self.models = {m.id: m for m in (sample_models() if models is None else models)}
        self.checks: list[LicenceDecision] = []
        """Every decision, in order, so that a test can see who asked."""

        self._blocked: dict[str, str] = {}
        self._approved: set[tuple[str, str | None]] = set()
        self._confirmed: set[str] = set()
        self._folders: dict[str, Path] = {}
        self._gaps: dict[str, tuple[ModelGap, ...]] = {}
        self.too_large: set[str] = set()
        """Models that `runs_here` says "no" for."""

        self.downloads: dict[str, Path] = {}
        """Models that `fetch` can bring, and the folder of your test that holds their files."""

    def block(self, model_id: str, reason: str = "A sample rule blocks this model.") -> None:
        self._blocked[model_id] = reason

    def approve(self, model_id: str, *, line_id: str | None = None) -> None:
        """Attach a made-up legal approval, for every line or for one."""
        self._approved.add((model_id, line_id))

    def confirm_conditions(self, model_id: str) -> None:
        self._confirmed.add(model_id)

    def put_local_files(
        self, model_id: str, folder: Path, *, gaps: Sequence[ModelGap] = ()
    ) -> None:
        """Say that a folder of your test holds the files of this model."""
        self._folders[model_id] = folder
        self._gaps[model_id] = tuple(gaps)

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        model = self.get_model(model_id)
        folder = self._folders.get(model_id)
        if folder is None:
            raise ModelNotOnThisComputerError(model.name)
        gaps = self._gaps[model_id]
        if to_train and gaps:
            raise ModelIncompleteError(model.name, gaps)
        files = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.iterdir())
            if path.is_file()
        }
        return LocalModel(
            model_id=model_id,
            folder=folder,
            revision=model.revision or "0" * 40,
            files=files,
            weights_digest=weights_digest(
                {name: digest for name, digest in files.items() if name.endswith(".safetensors")}
            ),
            gaps=gaps,
        )

    def check_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        """The fake reads the files at every call, so there is nothing to compare."""
        return self.local_files(model_id, to_train=to_train)

    def fetch(
        self,
        model_id: str,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        job_id: str | None = None,
        to_train: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> LocalModel:
        """Gives the folder of `put_local_files`. A model of `downloads` arrives now."""
        decision = self.licence_check(
            model_id, Purpose.BASE, project_id=project_id, line_id=line_id, job_id=job_id
        )
        if not decision.allowed:
            raise CatalogueError(decision.reason, next_step=decision.next_step)
        if model_id not in self._folders and model_id in self.downloads:
            size = self.get_model(model_id).download_bytes.value or 0
            for done in (0, size // 2, size):
                if is_cancelled and is_cancelled():
                    raise CatalogueError("The sample download was stopped.")
                if on_progress:
                    on_progress(done, size)
            self.put_local_files(model_id, self.downloads[model_id])
        return self.local_files(model_id, to_train=to_train)

    def fetch_estimate(self, model_id: str) -> FetchEstimate:
        model = self.get_model(model_id)
        if model_id in self._folders:
            return FetchEstimate(missing_bytes=0, seconds=0.0)
        return FetchEstimate(missing_bytes=model.download_bytes.value)

    def get_model(self, model_id: str) -> ModelEntry:
        try:
            return self.models[model_id]
        except KeyError:
            raise UnknownModelError(model_id) from None

    def list_models(self, *, project_id: str | None = None) -> tuple[ModelEntry, ...]:
        return tuple(
            self.models[key]
            for key in sorted(self.models)
            if key not in self._blocked and self.models[key].kind is not ModelKind.TUNED
        )

    def default_teacher(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> ModelEntry | None:
        model = self.models.get(OPEN_TEACHER_ID)
        return model if model is not None and model.id not in self._blocked else None

    def runs_here(self, model_id: str) -> RunsHereAnswer:
        """Every open model runs on the made-up computer, except those in `too_large`."""
        model = self.get_model(model_id)
        if model.kind is ModelKind.HOSTED:
            return RunsHereAnswer(result=RunsHere.NO, reason="It runs only at its provider.")
        needed = model.weights_bytes(4)
        if model_id in self.too_large:
            return RunsHereAnswer(
                result=RunsHere.NO,
                reason="Sample: this model needs more memory than this computer has.",
                needed_bytes=needed,
            )
        return RunsHereAnswer(
            result=RunsHere.YES, reason="Sample: this model fits.", needed_bytes=needed
        )

    def licence_chain(self, model_id: str) -> tuple[LicenceStep, ...]:
        steps: list[LicenceStep] = []
        next_id: str | None = model_id
        while next_id is not None:
            model = self.get_model(next_id)
            steps.append(
                LicenceStep(
                    model_id=model.id,
                    model_name=model.name,
                    weights_licence=model.weights_licence,
                    code_licence=model.code_licence,
                )
            )
            next_id = model.base_model_id
        return tuple(steps)

    def licence_check(
        self,
        model_id: str,
        purpose: Purpose,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        job_id: str | None = None,
        route_id: str | None = None,
        only_look: bool = False,
    ) -> LicenceDecision:
        decision = self._decide(model_id, Purpose(purpose), line_id)
        if not only_look:
            self.checks.append(decision)
        return decision

    def _decide(self, model_id: str, purpose: Purpose, line_id: str | None) -> LicenceDecision:
        model = self.models.get(model_id)
        if model is None:
            return LicenceDecision(
                allowed=False,
                code=DecisionCode.UNKNOWN_MODEL,
                model_id=model_id,
                purpose=purpose,
                reason=f"The model “{model_id}” is not in the catalogue, so its terms are unknown.",
                next_step="Pick a model from the catalogue, or import it first.",
            )
        licence = model.weights_licence
        approved = {(model_id, None), (model_id, line_id)} & self._approved
        shapes_data = purpose in (Purpose.TEACHER, Purpose.JUDGE_SHAPING)

        def answer(
            allowed: bool, code: DecisionCode, reason: str, next_step: str = ""
        ) -> LicenceDecision:
            return LicenceDecision(
                allowed=allowed,
                code=code,
                model_id=model_id,
                purpose=purpose,
                reason=reason,
                next_step=next_step,
                provider=model.publisher.value,
                terms_name=licence.name if licence else None,
                terms_version=licence.version if licence else None,
                terms_url=licence.url if licence else None,
                terms_read_on=licence.read_on if licence else None,
                approval_id="sample-approval" if approved else None,
                approved_by="Sample Counsel" if approved else None,
                unconfirmed_conditions=(
                    licence.conditions
                    if licence and code is DecisionCode.CONDITION_NOT_CONFIRMED
                    else ()
                ),
            )

        if model_id in self._blocked:
            return answer(
                False, DecisionCode.BLOCKED_BY_RULE, self._blocked[model_id], "Pick another model."
            )
        if licence is None or licence.licence_class is LicenceClass.UNKNOWN:
            return answer(
                False,
                DecisionCode.UNKNOWN_TERMS,
                f"The terms of {model.name} are unknown.",
                "Pick a model with known terms.",
            )
        if licence.licence_class is LicenceClass.CONDITIONAL and model_id not in self._confirmed:
            return answer(
                False,
                DecisionCode.CONDITION_NOT_CONFIRMED,
                f"The licence of {model.name} has a condition that nobody has confirmed.",
                "Confirm the condition in the catalogue.",
            )
        if licence.licence_class is LicenceClass.RESTRICTED:
            if purpose is Purpose.BASE:
                return answer(
                    False,
                    DecisionCode.NO_WEIGHTS,
                    f"{model.name} is a hosted service, so it cannot be tuned here.",
                    "Pick an open model.",
                )
            if shapes_data and not approved:
                return answer(
                    False,
                    DecisionCode.APPROVAL_NEEDED,
                    f"The terms of {model.name} limit training on its output.",
                    "Attach a legal approval, or pick an open teacher.",
                )
        return answer(True, DecisionCode.ALLOWED, f"{model.name} may be used for this.")
