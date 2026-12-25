"""One made-up answer for each of the seven verdicts, decided by the real rules.

The browser tests show them (`fixtures/fit/verdicts.json`). After a change of the rules or the words,
write the file again::

    uv run python -m nx_engine.modules.fit.tests.samples

Add a folder to get the web page files too, for example for a reading test::

    uv run python -m nx_engine.modules.fit.tests.samples /tmp/pages
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nx_engine.contracts.fit import FitVerdict, Override, OverrideReason, StartDecision, Verdict
from nx_engine.modules.fit import gate
from nx_engine.modules.fit.api import start_view
from nx_engine.modules.fit.tests import test_rules as table
from nx_engine.modules.fit.verdict.api import view
from nx_engine.modules.fit.verdict.facts import FitFacts, FitLimits, FitRivalFact
from nx_engine.modules.fit.verdict.page import Around, verdict_page
from nx_engine.modules.fit.verdict.rules import RULES_VERSION, decide
from nx_engine.modules.fit.verdict.service import SavedVerdict

FILE = Path(__file__).parents[5] / "fixtures" / "fit" / "verdicts.json"
ABOUT = "Made up. The task, the models, the numbers and the people here do not exist."
DAY = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
LINE, PROJECT = "Sample letters", "Sample claims"


def _no_payback(facts: FitFacts) -> FitFacts:
    rival = FitRivalFact(
        model_id="sample-cheap",
        label="Sample Cheap",
        break_even=34_796_666_667,
        price="0.18 USD",
    )
    return table.but(facts, rival=rival)


CHANGES: Mapping[Verdict, table.Change] = {
    Verdict.IMPROVE_PROMPT: table.better_prompt,
    Verdict.USE_RETRIEVAL: table.with_documents,
    Verdict.USE_SMALLER_MODEL: table.small_passes,
    Verdict.NO_PAYBACK: _no_payback,
    Verdict.NOT_YET: table.few_examples,
    Verdict.DISTIL: table.few_examples_and_a_teacher,
    Verdict.FINE_TUNE: lambda facts: facts,
}


def saved(
    change: table.Change, number: int = 1, *, changed_since: tuple[str, ...] = ()
) -> SavedVerdict:
    facts, limits = change(table.good()), FitLimits()
    found = decide(facts, limits)
    return SavedVerdict(
        verdict=FitVerdict(
            id=f"01900000-0000-7000-8000-0000000001{number:02}",
            line_id=table.ID,
            verdict=found.verdict,
            decided_at=DAY,
            rules_version=RULES_VERSION,
            headline=found.headline,
            decided_by=found.decided_by,
            findings=found.findings,
            next_step=found.next_step,
            missing=found.missing,
            warnings=found.warnings,
            changed_since=changed_since,
        ),
        project_id=table.ID,
        facts=facts,
        limits=limits,
        scores=found.scores,
    )


def samples() -> dict[Verdict, SavedVerdict]:
    return {
        verdict: saved(change, number)
        for number, (verdict, change) in enumerate(CHANGES.items(), start=1)
    }


def around(**changes: Any) -> Around:
    values: dict[str, Any] = {
        "line": LINE,
        "project": PROJECT,
        "made_at": DAY,
        "overrides": (),
        "active": None,
        "newer": None,
        "made_up": True,
    }
    return Around(**(values | changes))


def override(**changes: Any) -> Override:
    values: dict[str, Any] = {
        "id": "01900000-0000-7000-8000-000000000200",
        "line_id": table.ID,
        "overrules": Verdict.NO_PAYBACK,
        "approver": "Sample Approver",
        "kind": OverrideReason.PRIVACY,
        "reason": "These letters must not leave the company.",
        "created_at": DAY,
        "ends_on": DAY.date().replace(day=31),
    }
    return Override(**(values | changes))


def content() -> str:
    """What the routes answer, for each verdict."""
    found = {}
    for verdict, one in samples().items():
        answer = gate.from_verdict(one.verdict, None)
        start = answer if isinstance(answer, StartDecision) else answer.decision
        found[verdict.value] = {
            "verdict": view(one).model_dump(mode="json"),
            "start": start_view(start).model_dump(mode="json"),
        }
    return json.dumps({"about": ABOUT, "answers": found}, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(content(), encoding="utf-8")
    for folder in map(Path, sys.argv[1:]):
        folder.mkdir(parents=True, exist_ok=True)
        for name, one in samples().items():
            (folder / f"{name.value}.html").write_text(
                verdict_page(one, around()), encoding="utf-8"
            )
