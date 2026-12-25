"""Runs the tests that are named as proofs, and writes down what they showed and when."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

from nx_engine.modules.security.assurance.controls import ROOT, Control, Editions

OLD = timedelta(days=30)
"""(proposed) A test run that is older than this no longer counts."""
WARNING = (
    "**Nx FineTuningApp has no certificate, and nobody outside has checked this list.** It says "
    "which proof we have for which control. Whether that is enough is for an auditor to decide."
)


@dataclass(frozen=True, slots=True)
class Run:
    """What one named test or test file showed."""

    at: str
    commit: str
    system: str
    passed: int = 0
    failed: int = 0
    skipped: int = 0

    @property
    def words(self) -> str:
        if self.failed:
            return f"{self.failed} of {self.passed + self.failed} tests failed"
        if not self.passed:
            return "not run"
        skipped = f", {self.skipped} not run" if self.skipped else ""
        return f"{self.passed} tests passed{skipped}"


def collect(controls: Iterable[Control], now: datetime, system: str) -> dict[str, Run]:
    """Each named test file once. A run with changes that are not in git names no commit."""
    named = sorted({test for control in controls for test in control.tests})
    commit = _git("rev-parse", "--short", "HEAD") or "unknown"
    if _git("status", "--porcelain", "--untracked-files=no"):
        commit += " with changes"
    result = {}
    with tempfile.TemporaryDirectory() as folder:
        for number, test in enumerate(named):
            file = Path(folder) / f"{number}.xml"
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-n", "2", f"--junitxml={file}", test],
                cwd=ROOT,
                capture_output=True,
            )
            result[test] = Run(now.isoformat(timespec="minutes"), commit, system, *_counts(file))
    return result


def _counts(file: Path) -> tuple[int, int, int]:
    """When pytest wrote nothing, it did not even start: that is a failure, not "not run"."""
    if not file.is_file():
        return 0, 1, 0
    # pytest wrote this file a moment ago, so it is not data from outside.
    suites = list(ElementTree.parse(file).getroot().iter("testsuite"))  # noqa: S314
    all_, skipped = (sum(int(it.get(key, 0)) for it in suites) for key in ("tests", "skipped"))
    failed = sum(int(it.get("failures", 0)) + int(it.get("errors", 0)) for it in suites)
    return all_ - failed - skipped, failed, skipped


def _git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True)
    return done.stdout.strip()


def save(runs: Mapping[str, Run], file: Path) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({key: asdict(it) for key, it in runs.items()}, indent=1), "utf-8")


def load(file: Path) -> dict[str, Run]:
    if not file.is_file():
        return {}
    return {key: Run(**it) for key, it in json.loads(file.read_text("utf-8")).items()}


def state(control: Control, runs: Mapping[str, Run], now: datetime) -> str:
    """The worst of all proofs: one failed or old proof is enough to say so."""
    if not control.has_proof:
        return "missing"
    found = [runs.get(test) for test in control.tests]
    if any(run and run.failed for run in found):
        return "FAILED"
    if any(run is None or not run.passed for run in found):
        return "not run"
    if any(run and _age(run.at, now) > OLD for run in found) or any(
        (now.date() - it.on).days > it.days for it in control.by_hand
    ):
        return "too old"
    return control.state


def report(
    editions: Editions, controls: Sequence[Control], runs: Mapping[str, Run], now: datetime
) -> str:
    states = [state(control, runs, now) for control in controls]
    counts = ", ".join(f"{states.count(it)} {it}" for it in dict.fromkeys(sorted(states)))
    lines = [
        "# Proofs for SOC 2 and ISO 27001",
        "",
        WARNING,
        "",
        f"Written on {now:%Y-%m-%d %H:%M} UTC. {len(controls)} controls: {counts}.",
        "",
        *_editions(editions),
        "",
    ]
    for control, found in zip(controls, states, strict=True):
        lines += [f"## {control.id}: {found}", "", control.says, ""]
        lines += [f"- SOC 2: {', '.join(control.soc2)}. ISO 27001: {', '.join(control.iso)}"]
        for test in control.tests:
            run = runs.get(test)
            lines.append(f"- `{test}`: {_ran(run, now) if run else 'not run'}")
        lines += [f"- `{file}`: last changed {_changed(file, now)}" for file in control.files]
        for it in control.by_hand:
            age = (now.date() - it.on).days
            lines.append(
                f"- {it.what} ({it.link}), by {it.by}: {_days(age)} old, counts for {it.days} days"
            )
        lines += _rest(control)
        lines.append("")
    return "\n".join(lines)


def table(editions: Editions, controls: Sequence[Control]) -> str:
    """`docs/assurance/controls.md`: what is meant to prove what, without results that get old."""
    lines = [
        "# Which control has which proof",
        "",
        "Made from [controls.toml](controls.toml) with "
        "`uv run python -m nx_engine.modules.security.assurance table`. Do not edit it here.",
        "",
        WARNING,
        "",
        *_editions(editions),
        "",
        "| Control | SOC 2 | ISO 27001 | State | Proofs, limits and what is missing |",
        "| --- | --- | --- | --- | --- |",
    ]
    for control in controls:
        proofs = [
            f"[{file.rpartition('/')[2]}](../../{file.partition('::')[0]})"
            for file in (*control.tests, *control.files)
        ]
        proofs += [f"[{it.what}]({it.link})" for it in control.by_hand]
        cell = "<br>".join([*([", ".join(proofs)] if proofs else []), *_rest(control, bullet="")])
        lines.append(
            f"| **{control.id}** {control.says} | {', '.join(control.soc2)} | "
            f"{', '.join(control.iso)} | {control.state} | {cell} |"
        )
    return "\n".join(lines) + "\n"


def _editions(editions: Editions) -> list[str]:
    return [
        f"- SOC 2 numbers: [{editions.soc2}]({editions.soc2_source}). {editions.soc2_next} "
        f"([source]({editions.soc2_next_source}))",
        f"- ISO numbers: [{editions.iso}]({editions.iso_source}). {editions.iso_next}",
        f"- Looked for newer editions on {editions.looked_on}",
    ]


def _rest(control: Control, bullet: str = "- ") -> list[str]:
    issue = f" (#{control.issue})" if control.issue else ""
    return [
        *([f"{bullet}Limits: {control.limits}"] if control.limits else []),
        *([f"{bullet}Missing: {control.missing}{issue}"] if control.missing else []),
        *([f"{bullet}The company decides: {control.company}"] if control.company else []),
    ]


def _ran(run: Run, now: datetime) -> str:
    return f"{run.words}, {_days(_age(run.at, now).days)} old, commit {run.commit}, {run.system}"


def _changed(file: str, now: datetime) -> str:
    at = _git("log", "-1", "--format=%cI", "--", file)
    return f"{_days(_age(at, now).days)} ago" if at else "never, it is not in git yet"


def _age(at: str, now: datetime) -> timedelta:
    return now - datetime.fromisoformat(at).astimezone(UTC)


def _days(number: int) -> str:
    return "1 day" if number == 1 else f"{number} days"
