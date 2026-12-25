"""The engine for looking at the screens of a distillation: `distill` and `training` are real, and
every other module is a stand-in with made-up data. `apps/desktop/e2e/distill.browser.ts` starts
it, and you can too:

    uv run python -m nx_engine.modules.distill.tests.lab_server --data-dir <empty folder>

It speaks the same protocol as `python -m nx_engine`.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

from nx_engine import __main__ as engine
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core.modules import all_modules
from nx_engine.fakes import catalogue, curation, datasets, evaluation, llm, pricing
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, OTHER_STUDENT_ID
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from .stand_ins import (
    HOSTED_ID,
    SampleEvaluation,
    catalogue_with_files,
    made_up_price,
    sample_passages,
)

REAL = ("distill", "training")


def tests_of_models() -> SampleEvaluation:
    """The open teacher is better in both categories. The hosted one is better in “Motor” only."""
    found = SampleEvaluation()
    found.set_categories(OPEN_TEACHER_ID, {"Motor": (185, 200), "Travel": (190, 200)})
    found.set_categories(HOSTED_ID, {"Motor": (194, 200), "Travel": (130, 200)})
    found.set_categories(OPEN_STUDENT_ID, {"Motor": (110, 200), "Travel": (156, 200)})
    return found


def answer(request: GenerateRequest) -> str:
    """Every ninth question gets a refusal, and the answers become longer and longer."""
    question = request.messages[-1].content.rsplit("\n\n", 1)[-1]
    number = int(next(iter(re.findall(r"\d+", question)), "0"))
    time.sleep(0.01)
    if number % 9 == 4:
        return "I'm sorry, but I can't help with that."
    days = " ".join(f"Day {day}: a sample step." for day in range(1, 3 + number // 40))
    return f"SAMPLE ANSWER {number}, {request.sample + 1}. {days}"


def answers_of_experts() -> FakeDatasets:
    found = FakeDatasets()
    draft = found.create_draft(
        project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, name="Sample: Answers of experts"
    )
    found.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="user", content=f"Sample question {number} about a claim?"),
                    Message(role="assistant", content="SAMPLE ROW of an expert. " * 3),
                ),
                origin=RowOrigin.PERSON,
                written_by="Sample Expert",
            )
            for number in range(1000, 1040)
        ],
    )
    found.freeze(draft.id)
    return found


def main() -> int:
    others = [module.name for module in all_modules() if module.name not in REAL]
    os.environ["NX_ALLOW_FAKES"] = "1"
    os.environ["NX_ENABLE_MODULES"] = ",".join(REAL)
    os.environ["NX_DISABLE_MODULES"] = ",".join(others)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        models = catalogue_with_files(Path(folder))
        models.approve(HOSTED_ID)
        models.block(OTHER_STUDENT_ID)
        rows = answers_of_experts()
        # The registry looks these up by name when a module first asks for them.
        vars(catalogue)["FakeCatalogue"] = lambda: models
        teacher = FakeLlm(models)
        teacher.answer = answer
        vars(llm)["FakeLlm"] = lambda: teacher
        vars(datasets)["FakeDatasets"] = lambda: rows
        vars(pricing)["FakePricing"] = lambda: FakePricing(token_prices=[made_up_price()])
        vars(evaluation)["FakeEvaluation"] = tests_of_models
        vars(curation)["FakeCuration"] = lambda: FakeCuration(sample_passages())
        return engine.main()


if __name__ == "__main__":
    sys.exit(main())
