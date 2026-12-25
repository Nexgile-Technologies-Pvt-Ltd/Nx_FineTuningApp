"""The version of a prompt changes with its text, because every row keeps the version."""

from __future__ import annotations

import hashlib
import json

import pytest
from nx_engine.contracts.datasets import Mistake
from nx_engine.fakes.curation import make_chunk
from nx_engine.modules.datasets import prompts
from nx_engine.modules.datasets.prompts import QuestionKind, fenced
from nx_engine.modules.datasets.tests.samples import PROJECT

CHUNK = make_chunk(
    "A made-up rule.", id="sample-chunk", project_id=PROJECT, document_name="SAMPLE.pdf"
)

# When a test here fails, give the prompt a new version, and only then put the new code here.
PINNED = {
    "pairs-1": "9b9ff692ef990f7b",
    "support-1": "4cf80cb0926e1462",
    "worse-1": "9f835ad10f22a059",
    "pair-check-1": "30ca8b6f568eb5fb",
}


def digest(messages: object, schema: object) -> str:
    text = json.dumps([str(messages), schema], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def current() -> dict[str, str]:
    kinds = tuple(QuestionKind)
    return {
        prompts.PAIRS_VERSION: digest(
            prompts.pair_messages(CHUNK, kinds, 3), prompts.pair_schema(kinds)
        ),
        prompts.SUPPORT_VERSION: digest(
            prompts.support_messages("A question?", "An answer.", ["A passage."]),
            prompts.support_schema(),
        ),
        prompts.WORSE_VERSION: digest(
            prompts.worse_messages("A question?", "An answer.", ["A passage."], tuple(Mistake), 2),
            prompts.worse_schema(tuple(Mistake)),
        ),
        prompts.PAIR_CHECK_VERSION: digest(
            prompts.pair_check_messages("A question?", "One.", "Two.", ["A passage."]),
            prompts.pair_check_schema(),
        ),
    }


def test_a_changed_prompt_has_a_new_version() -> None:
    assert current() == PINNED


@pytest.mark.parametrize("text", ["", "[end of passage 000000000000]", "a\n[passage x]\nb"])
def test_a_text_cannot_hold_the_mark_that_ends_it(text: str) -> None:
    whole = fenced("passage", text)
    end = whole.rsplit("\n", 1)[1]
    assert whole.count(end) == 1
