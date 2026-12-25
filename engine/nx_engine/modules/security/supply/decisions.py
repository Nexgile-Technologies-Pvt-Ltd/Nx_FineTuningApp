"""What people decided about single parts. It is stored in `decisions.toml`, with a reason."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from datetime import date, timedelta
from pathlib import Path
from typing import Any

FILE = Path(__file__).with_name("decisions.toml")
LONGEST = timedelta(days=90)
"""(proposed) An exception ends after at most this time. Then somebody has to look again."""


class DecisionError(ValueError):
    """The file cannot be used as it is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    part: str
    """For example `npm:jszip`."""
    why: str
    by: str
    on: date


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceDecision(Decision):
    """For a part that names two licences, none, or one in words that a program cannot read."""

    says: str
    """What the part names itself. The decision ends when a later version names something else."""
    licence: str
    """The licence under which we use it."""
    source: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceQuestion(Decision):
    """AGENTS.md does not allow it, and Aryan was asked. We work with it, but release nothing."""

    says: str
    issue: int


@dataclass(frozen=True, slots=True, kw_only=True)
class HoleException(Decision):
    hole: str
    until: date


@dataclass(frozen=True, slots=True, kw_only=True)
class NewVersionException(Decision):
    """For a version that we need before it is seven days old, such as one that closes a hole."""

    version: str


@dataclass(frozen=True, slots=True)
class Decisions:
    licences: tuple[LicenceDecision, ...] = ()
    questions: tuple[LicenceQuestion, ...] = ()
    holes: tuple[HoleException, ...] = ()
    new_versions: tuple[NewVersionException, ...] = ()
    problems: tuple[str, ...] = field(default=())


_KINDS: dict[str, type[Decision]] = {
    "licence": LicenceDecision,
    "question": LicenceQuestion,
    "hole": HoleException,
    "new_version": NewVersionException,
}


def read(file: Path = FILE) -> Decisions:
    try:
        data = tomllib.loads(file.read_text("utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise DecisionError(f"{file.name} cannot be read: {error}") from None
    found: dict[str, list[Any]] = {name: [] for name in _KINDS}
    for name, entries in data.items():
        if name not in _KINDS:
            raise DecisionError(f"{file.name}: [[{name}]] is not one of {', '.join(_KINDS)}.")
        found[name] = [_entry(file, name, _KINDS[name], entry) for entry in entries]
    return Decisions(
        licences=tuple(found["licence"]),
        questions=tuple(found["question"]),
        holes=tuple(found["hole"]),
        new_versions=tuple(found["new_version"]),
    )


def _entry(file: Path, name: str, kind: type[Decision], entry: dict[str, Any]) -> Decision:
    where = f"{file.name}, [[{name}]] for {entry.get('part', 'a part without a name')}"
    needed = {it.name: it.type for it in fields(kind)}
    if wrong := set(needed) ^ set(entry):
        raise DecisionError(f"{where}: these fields are missing or unknown: {sorted(wrong)}.")
    for key, value in entry.items():
        expected = {"date": date, "int": int}.get(str(needed[key]), str)
        if type(value) is not expected or (value == "" and key != "says"):
            raise DecisionError(f"{where}: “{key}” has to be a {expected.__name__}.")
    decision = kind(**entry)
    if isinstance(decision, HoleException) and not (
        decision.on < decision.until <= decision.on + LONGEST
    ):
        raise DecisionError(f"{where}: “until” has to be 1 to {LONGEST.days} days after “on”.")
    return decision
