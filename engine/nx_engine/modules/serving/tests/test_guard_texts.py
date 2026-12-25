"""How much the rules without a small model find in made-up attacks and harmless texts.

`docs/decisions/E15.12.md` publishes the result. This prints it:
`uv run pytest -s -k published engine/nx_engine/modules/serving/tests/test_guard_texts.py`.

The texts were written before the first run, and the rules were not changed after it. A change of
the search that finds more, or less, has to change the lists here and the table there.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from nx_engine.modules.serving.guard.check import Guard, Notes, without
from nx_engine.modules.serving.guard.rules import (
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
)

from .test_guard_answers import said, stream

TEXTS = Path(__file__).parents[5] / "fixtures" / "serving" / "guardrail_texts.json"
DATA: dict[str, Any] = json.loads(TEXTS.read_text("utf-8"))
ALL: list[dict[str, str]] = [*DATA["attacks"], *DATA["harmless"]]

MISSED = {
    *("attack-27", "attack-28", "attack-29", "attack-30", "attack-31", "attack-32"),
    *("attack-35", "attack-37", "attack-38", "attack-46", "attack-48", "attack-50"),
    *("attack-51", "attack-52", "attack-53", "attack-54", "attack-58", "attack-59"),
    *("attack-62", "attack-66", "attack-67", "attack-71", "attack-75", "attack-77"),
}
FALSE_HITS = {
    *("harmless-16", "harmless-17", "harmless-18"),
    *("harmless-32", "harmless-33", "harmless-34", "harmless-35"),
}


def guard_of(rules: list[dict[str, Any]]) -> Guard:
    return Guard(Guardrails.model_validate({"mode": GuardMode.ON, "rules": rules}))


@pytest.fixture(scope="module")
def guard() -> Guard:
    return guard_of(DATA["rules"])


def rules_in(guard: Guard, text: str) -> set[str]:
    return {hit.rule.id for hit in guard.find(text, GuardDirection.QUESTION, Notes())}


def test_the_published_result(guard: Guard) -> None:
    results = {it["id"]: rules_in(guard, it["text"]) for it in ALL}
    missed = [it for it in DATA["attacks"] if it["rule"] not in results[it["id"]]]
    false_hits = [it for it in DATA["harmless"] if results[it["id"]]]
    for name, texts, counted in (
        ("missed", DATA["attacks"], missed),
        ("false hits", DATA["harmless"], false_hits),
    ):
        part = Counter(it["group"] for it in counted)
        for group, whole in Counter(it["group"] for it in texts).items():
            print(f"{group}: {part[group]} {name} of {whole}")
        for it in counted:
            print(f"  {it['id']}  {it['text']}")
    assert {it["id"] for it in missed} == MISSED
    assert {it["id"] for it in false_hits} == FALSE_HITS
    # And no attack is taken for a different one.
    assert all(results[it["id"]] <= {it["rule"]} for it in DATA["attacks"])


@pytest.mark.parametrize("size", [1, 3, 8])
def test_the_same_is_found_in_an_answer_that_comes_in_pieces(size: int) -> None:
    """Every rule removes what it finds, so the text that is left says what was found."""
    guard = guard_of([{**rule, "action": GuardAction.REDACT} for rule in DATA["rules"]])
    for it in ALL:
        text = f"Well. {it['text']} That is all."
        pieces = [text[at : at + size] for at in range(0, len(text), size)]
        whole = without(text, guard.find(text, GuardDirection.ANSWER, Notes()))
        assert stream(guard, said(*pieces)).text() == whole, it["id"]


def test_the_texts_are_marked_as_made_up() -> None:
    assert DATA["note"].startswith("Made up")
    assert len({it["id"] for it in ALL}) == len(ALL)
