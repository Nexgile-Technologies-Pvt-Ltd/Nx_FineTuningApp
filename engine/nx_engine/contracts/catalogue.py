"""What the model catalogue and the licence gate offer to other modules.

Owner: dev12 (E12). Plain Python on purpose: this file imports nothing outside
the standard library, so every module can use it before the rest is installed.

The two calls most modules need::

    entry = catalogue.get_model("qwen3.8-27b")
    decision = catalogue.licence_check(entry.id, Purpose.TEACHER, line_id=line_id)
    if not decision.allowed:
        show(decision.reason, decision.next_step)

An unknown model, or a model with unknown terms, is always refused.
This gate is not legal advice, and every screen that shows it says so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from nx_engine.contracts.compute import ModelShape

NOT_LEGAL_ADVICE = (
    "This check follows the terms as we read them on the date shown. It is not legal advice."
)

TOPIC_TERMS_CHANGED = "catalogue.terms_changed"
"""On `core.events`: somebody has to decide about a licence, terms or a day of retirement (CAT-6).
The data holds change_id. When it is about the lines of one project, it also holds project_id and
open: how many tasks of this project still wait for a decision."""

TOPIC_RETEST = "catalogue.retest"
"""On `core.events`: a test of new base models changed (CAT-7). The data holds retest_id, line_id,
project_id and state. The state `asks` waits for a person."""


class Purpose(StrEnum):
    """Why a model is used. The licence gate answers for exactly one of these."""

    BASE = "base"
    """The model is downloaded, tuned or served."""

    TEACHER = "teacher"
    """Its answers or token scores become training data."""

    JUDGE_SHAPING = "judge_shaping"
    """Its scores filter, rank or change training data. Checked like a teacher (CAT-5)."""

    JUDGE_REPORTING = "judge_reporting"
    """Its output is only measured or shown, and never reaches training data.

    Use this for judges that report a score, for reference answers and for fit tests.
    """


class ModelKind(StrEnum):
    OPEN_WEIGHTS = "open_weights"
    """Weights that can be downloaded, from the installed catalogue."""

    HOSTED = "hosted"
    """Reached only through a provider's service."""

    IMPORTED = "imported"
    """Open weights that the user imported (E12.2)."""

    TUNED = "tuned"
    """A version from our own registry, built on another entry."""


class ModelUse(StrEnum):
    """What the model was made for."""

    CHAT = "chat"
    PRETRAINED = "pretrained"
    """Continues text and has no chat template. It has to be tuned before it can chat."""

    EMBEDDING = "embedding"


class LicenceClass(StrEnum):
    """How the gate treats a licence. The licence name itself is in `Licence.name`."""

    PERMISSIVE = "permissive"
    CONDITIONAL = "conditional"
    """Allowed after the user confirms a condition, such as a revenue limit."""

    RESTRICTED = "restricted"
    """Training on output is limited. Needs a legal approval as teacher or shaping judge."""

    UNKNOWN = "unknown"


class DecisionCode(StrEnum):
    """The stable codes of `LicenceDecision.code`."""

    ALLOWED = "allowed"
    UNKNOWN_MODEL = "unknown_model"
    UNKNOWN_TERMS = "unknown_terms"
    BLOCKED_BY_RULE = "blocked_by_rule"
    CONDITION_NOT_CONFIRMED = "condition_not_confirmed"
    APPROVAL_NEEDED = "approval_needed"
    APPROVAL_ENDED = "approval_ended"
    NO_WEIGHTS = "no_weights"
    """A hosted model cannot be tuned or served here."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Fact[T]:
    """One fact with the place and the day it was read. `value=None` means "unknown"."""

    value: T | None = None
    source_url: str | None = None
    read_on: date | None = None
    note: str | None = None

    @property
    def known(self) -> bool:
        return self.value is not None

    def __str__(self) -> str:
        return "unknown" if self.value is None else str(self.value)


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceCondition:
    """Something the user has to confirm before use, such as a revenue limit."""

    id: str
    text: str
    source_url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Licence:
    """The licence of one part of a model, or the terms of a hosted service."""

    name: str
    """An SPDX identifier where one exists, for example `Apache-2.0`."""

    licence_class: LicenceClass
    version: str
    """The version or effective date of the text. Stored with every generated row (DAT-11)."""

    url: str
    read_on: date
    summary: str = ""
    """What it says about training on output, in our words."""

    conditions: tuple[LicenceCondition, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelArchitecture:
    """The numbers of `config.json` that decide how much memory a model needs."""

    name: str
    layers: int
    hidden_size: int
    attention_heads: int
    key_value_heads: int
    intermediate_size: int
    vocabulary_size: int
    source_url: str
    read_on: date


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelEntry:
    """One model in the catalogue. Facts that nobody could check are "unknown"."""

    id: str
    name: str
    kind: ModelKind
    use: ModelUse = ModelUse.CHAT
    provider: str | None = None
    """For hosted models: `anthropic`, `openai`, `google` or `xai`."""

    publisher: Fact[str]
    origin_country: Fact[str]
    """ISO 3166-1 alpha-2 code of the publisher's home country."""

    parameters: Fact[int]
    active_parameters: Fact[int]
    """Differs from `parameters` only for mixture-of-experts models."""

    context_length: Fact[int]
    """Tokens."""

    download_bytes: Fact[int]
    """Size of the safetensors files."""

    gpu_need: Fact[str] = Fact()
    """What the publisher says, in its own words. See `weights_bytes` for our own calculation."""

    max_output_tokens: Fact[int] = Fact()
    architecture: ModelArchitecture | None = None

    weights_licence: Licence | None
    """None means unknown, and the gate refuses it."""

    code_licence: Licence | None = None
    """Only set when it differs from the licence of the weights."""

    further_terms: tuple[Licence, ...] = ()
    """Terms that apply on another route to the same model, such as a marketplace."""

    repository: str | None = None
    revision: str | None = None
    """The fixed commit that was checked."""

    base_model_id: str | None = None
    """For tuned models: the entry that this one was built on."""

    aliases: tuple[str, ...] = ()
    """Other names for exactly this model, such as its ID on a marketplace."""

    trained_on_restricted_output: Fact[bool] = Fact()
    """Whether the publisher says that a restricted model's output was used."""

    retires_on: Fact[date] = Fact()
    sample_data: bool = False
    """True for made-up entries from the fake."""

    def weights_bytes(self, bits: int) -> int | None:
        """Memory for the weights alone: parameters x bits / 8. A run needs more than this."""
        if self.parameters.value is None:
            return None
        return self.parameters.value * bits // 8

    def shape(self) -> ModelShape | None:
        """What `compute` needs to estimate memory and time. None when the size is unknown."""
        if self.parameters.value is None:
            return None
        details = self.architecture
        if details is None:
            return ModelShape(parameters=self.parameters.value)
        return ModelShape(
            parameters=self.parameters.value,
            layers=details.layers,
            hidden_size=details.hidden_size,
            attention_heads=details.attention_heads,
            key_value_heads=details.key_value_heads,
            intermediate_size=details.intermediate_size,
            vocabulary_size=details.vocabulary_size,
            architecture=details.name,
        )


class ModelGap(StrEnum):
    """What the files of a model lack for training. Everything else works without it."""

    TOKENIZER = "tokenizer"
    CHAT_TEMPLATE = "chat_template"


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalModel:
    """The files of a model on this computer, checked when they arrived."""

    model_id: str
    folder: Path
    """Safetensors, config and tokenizer files, ready to read. Never write into it."""

    revision: str
    """The exact commit. For a model from a folder of the user: its `weights_digest`."""

    files: Mapping[str, str]
    """Each file name with its SHA-256."""

    weights_digest: str
    """`registry.weights_digest(...)` over the safetensors files."""

    gaps: tuple[ModelGap, ...] = ()
    """A model with a gap must not be trained. `to_train=True` refuses it for you."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FetchEstimate:
    """What it takes to have a model on this computer."""

    missing_bytes: int | None
    """0 when it is here. None when nobody knows the size."""

    seconds: float | None = None
    """None until this computer has loaded something large, so that its speed is known."""


class RunsHere(StrEnum):
    YES = "yes"
    PERHAPS = "perhaps"
    """The estimate is close to the limit."""

    NO = "no"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunsHereAnswer:
    """Whether a model can answer on this computer, and why."""

    result: RunsHere
    reason: str
    needed_bytes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceStep:
    """One link in the chain from a tuned model down to its first base model."""

    model_id: str
    model_name: str
    weights_licence: Licence | None
    code_licence: Licence | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceDecision:
    """The answer of the gate. `code` is stable, `reason` and `next_step` are for people."""

    allowed: bool
    code: DecisionCode
    model_id: str
    purpose: Purpose
    reason: str
    next_step: str
    provider: str | None = None
    terms_name: str | None = None
    terms_version: str | None = None
    terms_url: str | None = None
    terms_read_on: date | None = None
    approval_id: str | None = None
    approved_by: str | None = None
    approval_ends_on: date | None = None
    unconfirmed_conditions: tuple[LicenceCondition, ...] = ()
    warnings: tuple[str, ...] = ()
    """Facts to show beside a "yes", for example that the model learned from GPT answers."""

    checked_at: datetime | None = None
    note: str = NOT_LEGAL_ADVICE


class CatalogueError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "catalogue.error"
    status = 400
    next_step = "Try again. If it happens again, open the catalogue and look at the model."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class UnknownModelError(CatalogueError):
    """No entry with this ID. The gate answers "no" for it instead of raising."""

    code = "catalogue.unknown_model"
    status = 404
    next_step = "Pick a model from the catalogue, or import it first."

    def __init__(self, model_id: str) -> None:
        self.model_id = model_id
        super().__init__(f"The model “{model_id}” is not in the catalogue.")


class ModelNotOnThisComputerError(CatalogueError):
    """The model is known, and its files are not here or are not complete."""

    code = "catalogue.model_not_on_this_computer"
    status = 409
    next_step = "Open the model in the catalogue and download it."

    def __init__(self, model_name: str, *, next_step: str | None = None) -> None:
        super().__init__(
            f"The files of {model_name} are not on this computer.", next_step=next_step
        )


class ModelIncompleteError(CatalogueError):
    """The model is here, and it lacks something that training needs."""

    code = "catalogue.model_incomplete"
    status = 409
    next_step = "Open the model in the catalogue, and add the missing files there."

    def __init__(self, model_name: str, gaps: Sequence[ModelGap]) -> None:
        words = {
            ModelGap.TOKENIZER: "tokenizer files",
            ModelGap.CHAT_TEMPLATE: "chat template",
        }
        super().__init__(
            f"{model_name} has no {' and no '.join(words[gap] for gap in gaps)}, so it cannot be "
            "trained."
        )
        self.gaps = tuple(gaps)


@runtime_checkable
class Catalogue(Protocol):
    """The interface. `nx_engine.fakes.catalogue.FakeCatalogue` is a working stand-in."""

    def get_model(self, model_id: str) -> ModelEntry:
        """Return one entry. Raises `UnknownModelError`."""
        ...

    def list_models(self, *, project_id: str | None = None) -> Sequence[ModelEntry]:
        """Return every entry that the rules of this project do not block, sorted by ID. The versions
        of the model registry are not among them: `get_model` knows each by its ID."""
        ...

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
        """Say whether this model may be used for this purpose. Never raises for an unknown model.

        Pass `project_id` and `line_id` whenever you have them. Rules belong to a project and
        approvals can belong to one line, so leaving them out can only give a stricter answer.
        The one exception is a route: a call without any of the three counts as an answer for
        users, and goes on under the terms from before a change until somebody decides (CAT-6).
        Whoever starts something new passes the project, or it can get an old answer.

        `router` passes the ID of its entry for the model as `route_id`. Then only an entry that
        was there when the change was found keeps the old terms, and a new one gets those of
        today. Without it, one old entry speaks for every other one of the same model.

        A newer list of models never stops what is there: a version that was registered before
        the change and a job that already asked keep their old terms, with a warning. A new use,
        every teacher and every judge that shapes data get the terms of today.

        Ask before each download, start of a run and start of a server. A job that asks more
        than once passes its `job_id`: when a new rule blocks the model in between, the job may
        finish and every other use is refused. An approval that ends stops the job as well.

        A list on a screen or a plan passes `only_look=True`. Otherwise every model in the list
        counts as used by the model line, and the user is warned about each of them when a rule
        changes.

        Ask before you open a database transaction of your own: the catalogue notes who uses
        which model, and SQLite has one writer at a time.
        """
        ...

    def default_teacher(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> ModelEntry | None:
        """The open teacher to offer first (CAT-4). None when the rules leave no allowed one."""
        ...

    def licence_chain(self, model_id: str) -> tuple[LicenceStep, ...]:
        """Return the licence of each step, starting with the model itself."""
        ...

    def runs_here(self, model_id: str) -> RunsHereAnswer:
        """Whether this computer is large enough to ask the model questions. It does not say
        whether the files are here, or whether another service offers the model."""
        ...

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        """Where the files of this model are. Raises `ModelNotOnThisComputerError`.

        It answers only where the files are. Ask `licence_check` whether you may use them. It
        looks at sizes and times, and reads a file again only when these differ from the last
        check. Call `check_files` right before a program loads the model.
        """
        ...

    def check_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        """Read every byte again and compare it with the digests. About a minute for 50 GB.

        Raises `ModelNotOnThisComputerError`, or a `CatalogueError` that names the changed file.
        """
        ...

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
        """Download the model at its fixed commit when it is not here, and return its files.

        This can take hours, so call it in a job or a thread, and never inside `db.session()`.
        `on_progress` gets the bytes that are here and the bytes in total, about once a second.
        It asks the licence gate first. When the download stops, what was loaded is kept, and the
        next call goes on from there. Raises a `CatalogueError` with the reason, for example when
        the user has not allowed the address yet.
        """
        ...

    def fetch_estimate(self, model_id: str) -> FetchEstimate:
        """How much `fetch` would load, and how long that takes. Asks nobody outside."""
        ...
