"""What a person chooses for one file, and what one entry becomes with it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from nx_engine.contracts.traces import (
    AnswerState,
    ConsentBasis,
    LeftOut,
    Origin,
    TracesError,
)
from nx_engine.modules.traces.capture import (
    DEFAULT_KEEP_DAYS,
    LONGEST_REASON,
    MOST_KEEP_DAYS,
)
from nx_engine.modules.traces.cleaning import NotStoredError
from nx_engine.modules.traces.digests import Digests
from nx_engine.modules.traces.imports.entries import Entry, Field, Unit, text_of
from nx_engine.modules.traces.imports.messages import hear, parsed
from nx_engine.modules.traces.shape import NotReadableError
from nx_engine.modules.traces.store import Incoming

DEFAULT_YES = "true"
_DEEPEST = 4
_MOST_PATHS = 300
_CUT_OFF = frozenset({"length", "max_tokens", "max_output_tokens", "incomplete"})


class InvalidImportError(TracesError):
    code = "traces.import_not_valid"
    next_step = "Change the marked field, then try again."


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportChoice:
    unit: Unit = Unit.CALLS
    paths: Mapping[Field, str] = field(default_factory=dict)
    """Where each field is in an entry, such as ``/metadata/user``. A missing one is not used."""
    yes_value: str = DEFAULT_YES
    """What the field for the consent says when the person agreed."""
    everybody_agreed: str = ""
    """Without a field for the consent: why everybody in this file agreed."""
    keep_days: int = DEFAULT_KEEP_DAYS
    local_only: bool = True


def check(choice: ImportChoice) -> None:
    if not choice.paths.get(Field.INPUT):
        raise InvalidImportError("Choose the field with the question.")
    if not choice.paths.get(Field.OUTPUT):
        raise InvalidImportError("Choose the field with the answer.")
    if choice.paths.get(Field.CONSENT):
        if not choice.yes_value.strip():
            raise InvalidImportError("Write the value that means yes.")
    elif not choice.everybody_agreed.strip():
        raise InvalidImportError(
            "Choose the field that holds the consent, or write down why everybody in this file"
            " agreed.",
            next_step="Without consent, nothing is stored.",
        )
    if len(choice.everybody_agreed.strip()) > LONGEST_REASON:
        raise InvalidImportError(f"Write the reason in at most {LONGEST_REASON} characters.")
    if not 1 <= choice.keep_days <= MOST_KEEP_DAYS:
        raise InvalidImportError(f"Choose from 1 to {MOST_KEEP_DAYS:,} days.")


def find(fields: Mapping[str, Any], path: str | None) -> Any:
    """What is at a path. Its steps are written as in https://www.rfc-editor.org/rfc/rfc6901"""
    if not path:
        return None
    value: Any = fields
    for step in path.removeprefix("/").split("/"):
        value = parsed(value)
        if not isinstance(value, Mapping):
            return None
        value = value.get(step.replace("~1", "/").replace("~0", "~"))
    return value


def paths_in(entries: Iterable[Entry]) -> list[str]:
    """Every field that one of these entries has a value in, the shortest first."""
    found: dict[str, None] = {}

    def walk(value: Any, before: str, depth: int) -> None:
        inside = parsed(value) if depth else value
        if not isinstance(inside, Mapping):
            return
        for name, item in inside.items():
            path = f"{before}/{str(name).replace('~', '~0').replace('/', '~1')}"
            if item in (None, "", [], {}) or len(found) >= _MOST_PATHS or len(path) > 200:
                continue
            found[path] = None
            if depth < _DEEPEST:
                walk(item, path, depth + 1)

    for entry in entries:
        walk(entry.fields, "", 0)
    return sorted(found, key=lambda path: (path.count("/"), path))


def says_yes(entry: Entry, choice: ImportChoice) -> bool:
    path = choice.paths.get(Field.CONSENT)
    if not path:
        return True
    value = find(entry.fields, path)
    said = str(value) if isinstance(value, bool) else text_of(value)
    return said.casefold() == choice.yes_value.strip().casefold()


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """Where the entries of a file go."""

    project_id: str
    agent_id: str
    origin: Origin
    import_id: str
    choice: ImportChoice


def incoming(entry: Entry, target: Target, digests: Digests, now: datetime) -> Incoming:
    """Raises NotStoredError and NotReadableError."""
    choice = target.choice
    if not says_yes(entry, choice):
        raise NotStoredError(LeftOut.NO_CONSENT)
    keep_until = entry.at + timedelta(days=choice.keep_days)
    if keep_until <= now:
        raise NotStoredError(LeftOut.TIME_IS_OVER)

    def value(which: Field) -> Any:
        return find(entry.fields, choice.paths.get(which))

    try:
        heard = hear(value(Field.INPUT), value(Field.OUTPUT))
    except NotReadableError:
        raise NotStoredError(LeftOut.NOT_READABLE) from None
    conversation, user = text_of(value(Field.CONVERSATION)), text_of(value(Field.USER))
    in_field = bool(choice.paths.get(Field.CONSENT))
    return Incoming(
        project_id=target.project_id,
        agent_id=target.agent_id,
        origin=target.origin,
        external_id=digests.of("entry", entry.id),
        import_id=target.import_id,
        at=entry.at,
        said=heard.said,
        state=_state(entry, heard.said.answer is not None, heard.finish_reason),
        consent=ConsentBasis.REQUEST if in_field else ConsentBasis.FILE,
        local_only=choice.local_only,
        keep_until=keep_until,
        conversation_key=_key(digests, target, "conversation", conversation),
        trace_key=_key(digests, target, "trace", entry.trace_id),
        user_digest=digests.of("user", user) if user else None,
        task=text_of(value(Field.TASK)) or None,
        model=text_of(value(Field.MODEL)) or None,
        input_tokens=entry.input_tokens,
        output_tokens=entry.output_tokens,
        total_ms=entry.total_ms,
    )


def _key(digests: Digests, target: Target, what: str, value: str) -> str | None:
    return f"{target.origin}/{digests.of(what, value)}" if value else None


def _state(entry: Entry, has_answer: bool, finish_reason: str | None) -> AnswerState:
    if not has_answer:
        return AnswerState.FAILED
    reason = (entry.finish_reason or finish_reason or "").lower()
    if entry.failed or reason in _CUT_OFF:
        return AnswerState.CUT_OFF
    return AnswerState.COMPLETE
