"""Reads `docs/assurance/controls.toml`, and refuses a list that hides a gap."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[5]
FOLDER = ROOT / "docs" / "assurance"
CONTROLS = FOLDER / "controls.toml"

# Only the numbers: the texts of both standards belong to their publishers.
SOC2 = tuple(
    [f"CC{part}.{n}" for part, last in enumerate((5, 3, 4, 2, 3, 8, 5, 1, 2), 1) for n in range(1, last + 1)]
    + [f"{part}.{n}" for part, last in (("A1", 3), ("C1", 2), ("PI1", 5)) for n in range(1, last + 1)]
    + [f"P{part}.{n}" for part, last in enumerate((1, 1, 2, 3, 2, 7, 1, 1), 1) for n in range(1, last + 1)]
)  # fmt: skip
ISO = tuple(
    f"A.{part}.{n}"
    for part, last in ((5, 37), (6, 8), (7, 14), (8, 34))
    for n in range(1, last + 1)
)


class ControlsError(Exception):
    """The list cannot be used as it is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ByHand:
    what: str
    link: str
    by: str
    on: date
    days: int
    """How long it counts, such as 365 for a yearly test."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Control:
    id: str
    says: str
    soc2: tuple[str, ...]
    iso: tuple[str, ...]
    tests: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    by_hand: tuple[ByHand, ...] = ()
    limits: str = ""
    missing: str = ""
    issue: int | None = None
    company: str = ""

    @property
    def has_proof(self) -> bool:
        return bool(self.tests or self.files or self.by_hand)

    @property
    def state(self) -> str:
        if not self.has_proof:
            return "missing"
        return "partly" if self.missing else "has a proof"


@dataclass(frozen=True, slots=True, kw_only=True)
class Editions:
    """The numbers change with the editions, so each report names them."""

    soc2: str
    soc2_source: str
    soc2_next: str
    soc2_next_source: str
    iso: str
    iso_source: str
    iso_next: str
    looked_on: date


def read(file: Path = CONTROLS, root: Path = ROOT) -> tuple[Editions, list[Control]]:
    data = tomllib.loads(file.read_text("utf-8"))
    try:
        editions = Editions(**data["editions"])
        controls = [_control(entry) for entry in data["control"]]
    except (KeyError, TypeError) as error:
        raise ControlsError(f"{file.name}: {error}") from error
    problems = [f"{control.id}: {it}" for control in controls for it in _problems(control, root)]
    ids = [control.id for control in controls]
    problems += [f"{it} is there twice" for it in sorted({it for it in ids if ids.count(it) > 1})]
    for name, numbers in (("SOC 2", SOC2), ("ISO 27001", ISO)):
        named = {it for control in controls for it in (*control.soc2, *control.iso)}
        if left := [it for it in numbers if it not in named]:
            problems.append(f"no control names {', '.join(left)} of {name}")
    if problems:
        raise ControlsError(f"{file.name}:\n" + "\n".join(problems))
    return editions, controls


def _control(entry: dict[str, Any]) -> Control:
    values: dict[str, Any] = {
        key: tuple(it) if isinstance(it, list) else it for key, it in entry.items()
    }
    values["by_hand"] = tuple(ByHand(**it) for it in entry.get("by_hand", ()))
    return Control(**values)


def _problems(control: Control, root: Path) -> list[str]:
    found = []
    if not control.has_proof and not control.missing:
        found.append("has no proof, and does not say what is missing")
    if control.missing and not control.issue and not control.company:
        found.append(
            "nobody works on what is missing: name an `issue` or a question to the `company`"
        )
    if wrong := [*(set(control.soc2) - set(SOC2)), *(set(control.iso) - set(ISO))]:
        found.append(f"{', '.join(sorted(wrong))} is in neither standard")
    found += [f"{it} does not exist" for it in control.files if not (root / it).is_file()]
    for test in control.tests:
        file, _, name = test.partition("::")
        path = root / file
        if not path.is_file():
            found.append(f"{file} does not exist")
        elif name and not re.search(rf"def {re.escape(name)}\b", path.read_text("utf-8")):
            found.append(f"{file} has no test {name}")
    return found
