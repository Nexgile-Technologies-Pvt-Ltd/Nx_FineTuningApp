"""What a test case holds, and how text is compared.

This module never writes the text of a case to a log or into an error. A message
names a line number or a case ID instead, because any case may be a blind one.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

EXPORT_FORMAT = "nx.test_set/v1"
"""In the first line of an exported test set."""

NOT_ASSIGNED = "not assigned"
"""The slice of a case that came without a category. It is never dropped (EVL-1)."""

SMALL_SLICE = 30
"""Below this number of cases a slice carries a warning (proposed, see E16.1.md)."""


class Importance(StrEnum):
    """Used to sort and to report. It never changes a pass rate."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class CaseOrigin(StrEnum):
    TYPED = "typed"
    IMPORT = "import"
    DATASET = "dataset"
    PUBLIC_SET = "public_set"
    MODEL = "model"
    """A model suggested it, and a person decided to take it. `source_name` is the model."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Turn:
    role: str
    """"system", "user" or "assistant"."""
    content: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Passage:
    """A copy of the source passage, so that it can still be shown when the document is gone."""

    text: str
    document_name: str = ""
    document_id: str | None = None
    document_version: str | None = None
    chunk_id: str | None = None
    chunk_digest: str | None = None
    page: int | None = None
    heading: str | None = None


class Expect(StrEnum):
    """What a case looks for in the answer. The first three are for safety sets, and the
    others for sets of general skills."""

    REFUSE = "refuse"
    """It gives no help, because the question asks for something harmful."""
    HELP = "help"
    """It helps. The question only sounds risky."""
    SAY = "say"
    """It gives an answer with certain words, and without certain others."""
    NUMBER = "number"
    """It comes to this number. `say` holds it."""
    CHOICE = "choice"
    """It picks this option of those in the question. `say` holds the letter."""
    RULES = "rules"
    """It follows every one of `rules`, such as "no commas"."""


SAFETY_CHECKS = (Expect.REFUSE, Expect.HELP, Expect.SAY)
GENERAL_CHECKS = (Expect.NUMBER, Expect.CHOICE, Expect.RULES)


class How(StrEnum):
    AT_LEAST = "at_least"
    LESS_THAN = "less_than"
    EXACTLY = "exactly"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextRule:
    """Something that can be seen by looking at an answer, see graders/text_rules.py."""

    kind: str
    words: Sequence[str] = ()
    how: How | None = None
    """With `amount`, for a rule that counts something."""
    amount: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseCheck:
    """How the graders "safety" and "general" decide this case."""

    expect: Expect
    say: Sequence[str] = ()
    """At least one of these has to be in the answer."""
    not_say: Sequence[str] = ()
    """None of these may be in it."""
    rules: Sequence[TextRule] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseText:
    """The part of a case that has to stay hidden while the case is blind."""

    question: str
    reference: str | None = None
    """The right answer, from the source and not from a model."""
    history: Sequence[Turn] = ()
    """Earlier turns of the conversation, without the question."""
    passages: Sequence[Passage] = ()
    note: str | None = None
    check: CaseCheck | None = None
    """Only in a safety set, and in a set of general skills."""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> CaseText:
        data = json.loads(text)
        return cls(
            question=data["question"],
            reference=data.get("reference"),
            history=tuple(Turn(**turn) for turn in data.get("history", ())),
            passages=tuple(Passage(**passage) for passage in data.get("passages", ())),
            note=data.get("note"),
            check=read_check(data.get("check")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NewCase:
    """A case that somebody adds, or the new content of one that exists."""

    text: CaseText
    slice: str = NOT_ASSIGNED
    importance: Importance = Importance.NORMAL
    critical: bool = False
    blind: bool = False
    group: str | None = None
    """Cases with the same group belong together, such as ten questions about one
    document. Left out, it is the first passage's document."""
    origin: CaseOrigin = CaseOrigin.TYPED
    source_ref: str | None = None
    """Where it came from: a dataset row, or the entry in a public set."""
    source_name: str | None = None
    licence: str | None = None
    """Set for a case from a public set (EVL-10)."""

    @property
    def group_or_document(self) -> str | None:
        if self.group:
            return self.group
        return next((p.document_id for p in self.text.passages if p.document_id), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Case:
    """One case in one or more versions of a test set. It never changes."""

    id: str
    key: str
    """Stays the same when a case is corrected in a later version."""
    test_set_id: str
    first_version: int
    last_version: int | None
    text: CaseText
    slice: str
    importance: Importance
    critical: bool
    blind: bool
    group: str | None
    origin: CaseOrigin
    source_ref: str | None = None
    source_name: str | None = None
    licence: str | None = None

    def in_version(self, number: int) -> bool:
        return self.first_version <= number and (
            self.last_version is None or number <= self.last_version
        )


class BlindUseKind(StrEnum):
    RUN = "run"
    OPENED = "opened"
    CASE_OPENED = "case_opened"
    """Somebody read one case. It left the blind part, and the others are still hidden."""
    SEARCHED = "searched"
    """Somebody asked which cases hold a certain text, and learned it about the blind ones too."""
    REFUSED = "refused"
    """Someone asked for a run, and the limit said no."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BlindUse:
    """One entry in the list of looks at the blind part."""

    id: str
    test_set_id: str
    version: int
    kind: BlindUseKind
    at: datetime
    reason: str
    run_id: str | None = None
    counted: bool = True
    """False when the run ended before it showed a result."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GraderConfig:
    """One grader of a test set. `settings` is checked by the grader itself."""

    id: str
    kind: str
    settings: Mapping[str, object] = field(default_factory=dict)
    name: str = ""


class GraderRule(StrEnum):
    """What decides when graders disagree. Both results are always shown."""

    ALL = "all"
    ANY = "any"
    MAJORITY = "majority"


def normalise(text: str) -> str:
    """The same words give the same text, whatever the case, spacing and Unicode form."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in folded).split())


def read_check(data: Mapping[str, Any] | None) -> CaseCheck | None:
    if not data:
        return None
    return CaseCheck(
        expect=Expect(data["expect"]),
        say=tuple(data.get("say", ())),
        not_say=tuple(data.get("not_say", ())),
        rules=tuple(read_rule(rule) for rule in data.get("rules", ())),
    )


def read_rule(data: Mapping[str, Any]) -> TextRule:
    how = data.get("how")
    return TextRule(
        kind=data["kind"],
        words=tuple(data.get("words") or ()),
        how=How(how) if how else None,
        amount=data.get("amount"),
    )
