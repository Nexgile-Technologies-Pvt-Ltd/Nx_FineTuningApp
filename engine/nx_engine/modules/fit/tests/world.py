"""Stand-ins and helpers for the tests of `fit`. All models, texts and results are made up."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.evaluation import EvaluationRun, Subject, SubjectKind
from nx_engine.contracts.fit import Fit
from nx_engine.core import registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.curation import make_chunk
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation, make_score
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.service import FitService

URL = "/api/v1/fit"


class ScriptedEvaluation(FakeEvaluation):
    """Gives each kind of subject its own result, not only each model."""

    def __init__(self) -> None:
        super().__init__()
        self.by_kind: dict[SubjectKind, tuple[int, int, int | None]] = {}
        """Cases that passed, cases without an answer, and the cost of 200 cases."""
        self.by_prompt: dict[str, tuple[int, int, int | None]] = {}
        """The same for one prompt. It wins over the kind."""

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        done = super()._finished(run)
        by_kind = self.by_kind.get(run.subject.kind, (176, 0, 40_000))
        passed, errors, cost = self.by_prompt.get(run.subject.prompt or "", by_kind)
        if run.subject.kind is not SubjectKind.PROMPT:
            passed, errors, cost = by_kind
        performance = replace(
            done.performance,
            cost_micros=cost,
            cost_per_1000_cases_micros=None if cost is None else cost * 5,
            currency=None if cost is None else "USD",
        )
        return replace(done, score=make_score(passed, 200, errors=errors), performance=performance)


class Options:
    """Does what the screen does."""

    def __init__(self, client: TestClient, evaluation: ScriptedEvaluation) -> None:
        self.client = client
        self.evaluation = evaluation

    def body(self, **changes: Any) -> dict[str, Any]:
        return {
            "line_id": CLAIMS_LINE_ID,
            "test_set_id": CLAIMS_TEST_SET_ID,
            "model_id": LOCAL,
            "small_models": [SMALL],
            **changes,
        }

    def prompt(self, text: str) -> str:
        answer = self.client.post(f"{URL}/prompts", json={"line_id": CLAIMS_LINE_ID, "text": text})
        assert answer.status_code == 201, answer.text
        return str(answer.json()["id"])

    def plan(self, **changes: Any) -> dict[str, Any]:
        answer = self.client.post(f"{URL}/options/plan", json=self.body(**changes))
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def post(self, **changes: Any) -> Any:
        return self.client.post(f"{URL}/options", json=self.body(**{"seen_cost": None, **changes}))

    def start(self, **changes: Any) -> dict[str, Any]:
        answer = self.post(**changes)
        assert answer.status_code == 202, answer.text
        return dict(answer.json())

    def subjects(self) -> list[Subject]:
        return [run.subject for run in self.evaluation.runs.values()]


LOCAL, SMALL, HOSTED = "sample-local", "sample-small", "claude-opus-5-6"


class Here(FakeCatalogue):
    """The two open models are on this computer, unless a test takes their files away."""

    files = True

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        if self.files and model_id in (LOCAL, SMALL):
            return cast(LocalModel, object())
        return super().local_files(model_id, to_train=to_train)


WATER = "A branch may approve water damage up to 5,000 euros."


def chunks(*texts: str, **changes: Any) -> list[Chunk]:
    return [
        make_chunk(text, project_id=CLAIMS_PROJECT_ID, document_id=f"document-{number}", **changes)
        for number, text in enumerate(texts)
    ]


def forget() -> FitService:
    """The service takes its neighbours once. Let it take the ones of the test."""
    service = cast(FitService, registry.get(Fit))
    for name in (
        "comparisons",
        "prompts",
        "estimates",
        "rivals",
        "probes",
        "_finder",
        "verdict_service",
        "baselines_service",
        "watch",
        "reviews",
    ):
        vars(service).pop(name, None)
    return service
