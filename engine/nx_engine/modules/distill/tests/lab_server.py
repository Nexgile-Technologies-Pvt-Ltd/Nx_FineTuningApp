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
from dataclasses import replace
from pathlib import Path

from nx_engine import __main__ as engine
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Cost,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.evaluation import Evaluation, SliceInfo
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.pricing import TokenUsage
from nx_engine.contracts.registry import Version
from nx_engine.contracts.training import RunState, Training
from nx_engine.core import registry as parts
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.core.types import utc_now
from nx_engine.fakes import catalogue, cost, curation, datasets, evaluation, llm, pricing, registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, OTHER_STUDENT_ID
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeRegistry

from .stand_ins import (
    HOSTED_ID,
    SampleEvaluation,
    catalogue_with_files,
    made_up_price,
    sample_passages,
    version_of,
)

REAL = ("distill", "training")


def tests_of_models() -> SampleEvaluation:
    """The open teacher is better in both categories. The hosted one is better in “Motor” only."""
    found = SampleEvaluation()
    found.test_sets[CLAIMS_TEST_SET_ID] = replace(
        found.test_sets[CLAIMS_TEST_SET_ID],
        slices=(SliceInfo(name="Motor", cases=150), SliceInfo(name="Travel", cases=150)),
    )
    found.set_categories(OPEN_TEACHER_ID, {"Motor": (185, 200), "Travel": (190, 200)})
    found.set_categories(HOSTED_ID, {"Motor": (194, 200), "Travel": (130, 200)})
    found.set_categories(OPEN_STUDENT_ID, {"Motor": (110, 200), "Travel": (156, 200)})
    return found


class VersionsOfTrainings(FakeRegistry):
    """Makes a version of a training that has succeeded, as the real registry does, and says how
    it will do in its test."""

    def __init__(self) -> None:
        super().__init__(samples=False)
        self._seen: set[str] = set()

    def find_by_run(self, run_id: str) -> Version | None:
        found = super().find_by_run(run_id)
        if found is not None or run_id in self._seen:  # `register` asks this too
            return found
        run = parts.get(Training).get_run(run_id)
        if run.state is not RunState.SUCCEEDED:
            return None
        self._seen.add(run_id)
        version = self.register(version_of(run))
        tests = parts.get(Evaluation)
        assert isinstance(tests, SampleEvaluation)
        tests.set_categories(
            version.id,
            {"Motor": (138, 200), "Travel": (149, 200)}
            if run.spec.name.startswith("Ordinary")
            else {"Motor": (176, 200), "Travel": (150, 200)},
        )
        return version


def write_in_the_ledger(request: GenerateRequest, text: str) -> None:
    """What the real `llm` does for each answer. The numbers of tokens are made up."""
    context = request.context
    parts.get(Cost).record(
        CostEntry(
            key=f"sample:{new_id()}",
            occurred_at=utc_now(),
            scope=CostScope(
                activity=Activity.GENERATION,
                project_id=context.project_id,
                line_id=context.line_id,
                job_id=context.job_id,
            ),
            source=CostSource(SourceKind.JOB, context.job_id or "sample"),
            item=request.model_id,
            path=THIS_COMPUTER if request.model_id == OPEN_TEACHER_ID else "direct:sample-provider",
            usage=TokenUsage(len(request.messages[-1].content) // 4, len(text) // 4),
        )
    )


def answer(request: GenerateRequest) -> str:
    """Every ninth question gets a refusal, and the answers become longer and longer."""
    text = text_of(request)
    write_in_the_ledger(request, text)
    return text


def text_of(request: GenerateRequest) -> str:
    question = request.messages[-1].content.rsplit("\n\n", 1)[-1]
    number = int(next(iter(re.findall(r"\d+", question)), "0"))
    time.sleep(0.01)
    if number % 9 == 4:
        return "I'm sorry, but I can't help with that."
    # The hosted teacher is two days later, so the two contradict each other on the same question.
    first = 3 if request.model_id == HOSTED_ID else 1
    days = " ".join(f"Day {first + step}: a sample step." for step in range(2 + number // 40))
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
        prices = FakePricing(token_prices=[made_up_price()])
        vars(pricing)["FakePricing"] = lambda: prices
        vars(cost)["FakeCost"] = lambda: FakeCost(prices)
        vars(evaluation)["FakeEvaluation"] = tests_of_models
        vars(registry)["FakeRegistry"] = VersionsOfTrainings
        vars(curation)["FakeCuration"] = lambda: FakeCuration(sample_passages())
        return engine.main()


if __name__ == "__main__":
    sys.exit(main())
