"""The whole module with stand-ins for every other one. All names and answers are made up."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace

from nx_engine.contracts.catalogue import ModelKind
from nx_engine.contracts.evaluation import EvaluationRun, Subject, TestSet
from nx_engine.contracts.llm import CancelToken, GenerateRequest, GenerateResult, Purpose
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import (
    FAILED_GATE_VERSION_ID,
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
    FakeRegistry,
)
from nx_engine.fakes.security import FakeAudit
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.evaluation.cases import NewCase
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.sealing import AesSealer
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.tests.helpers import KEY, LINE, Clock, memory_db, open_case
from nx_engine.modules.evaluation.testsets import SessionFactory

FRONTIER = "sample-frontier"
JUDGE = "sample-judge"
STOCK = "sample-stock"
CANDIDATE = PASSED_VERSION_ID
OTHER_CANDIDATE = FAILED_GATE_VERSION_ID
LIVE = LIVE_VERSION_ID


class ScriptedLlm(FakeLlm):
    """Answers every sample question right, except those in `wrong`."""

    def __init__(self, catalogue: FakeCatalogue) -> None:
        super().__init__(catalogue, answer=self._reply)
        self.wrong: dict[str, set[int]] = {}
        """By model: the numbers of the questions that it gets wrong."""
        self.versions: dict[str, str] = {}
        self.asked: Counter[str] = Counter()
        self.stop_after: tuple[int, CancelToken] | None = None
        self.on_call = lambda request: None
        self.reply_to: Callable[[GenerateRequest], str | None] = lambda request: None
        """Comes first. None leaves the answer to the sample questions below."""

    def _reply(self, request: GenerateRequest) -> str:
        if (reply := self.reply_to(request)) is not None:
            return reply
        found = re.search(r"(question) (\d+)\?", request.messages[-1].content)
        number = int(found[2]) if found else -1
        hidden = "XYZZY hidden answer" if "XYZZY" in request.messages[-1].content else None
        if request.model_id == JUDGE:
            return '{"reason": "A sample reason.", "passed": true, "tries_to_influence": false}'
        if number in self.wrong.get(request.model_id, set()):
            return "Something else"
        return f"{hidden or 'Sample answer'} {number}"

    def generate(
        self, request: GenerateRequest, purpose: Purpose, *, cancel: CancelToken | None = None
    ) -> GenerateResult:
        self.on_call(request)
        result = super().generate(request, purpose, cancel=cancel)
        self.asked[request.model_id] += 1
        version = self.versions.get(request.model_id, "sample-1")
        return replace(
            result,
            duration_ms=100,
            provenance=replace(result.provenance, model_version=version),
        )


class World:
    def __init__(self, *, frontier: bool = True, session: SessionFactory | None = None) -> None:
        self.catalogue = FakeCatalogue(
            [
                make_model(FRONTIER, name="Sample Frontier", kind=ModelKind.HOSTED),
                make_model(JUDGE, name="Sample Judge", kind=ModelKind.HOSTED),
                make_model(STOCK, name="Sample Stock 4B"),
                *(
                    make_model(version, kind=ModelKind.TUNED, base_model_id=STOCK)
                    for version in (CANDIDATE, OTHER_CANDIDATE, LIVE)
                ),
            ]
        )
        self.llm = ScriptedLlm(self.catalogue)
        self.session = session or memory_db()
        self.projects = FakeProjects()
        self.registry = FakeRegistry()
        self.serving = FakeServing()
        self.audit = FakeAudit()
        self.clock = Clock()
        self.sandbox = Sandbox()
        self.service = self.open()
        if frontier:
            self.choose_frontier()

    def open(self) -> EvaluationService:
        """The module as it is after a start of the app, with what the database holds."""
        self.service = EvaluationService(
            session=self.session,
            read=self.session,
            sealer=AesSealer(KEY),
            projects=self.projects,
            datasets=FakeDatasets(),
            audit=self.audit,
            llm=self.llm,
            catalogue=self.catalogue,
            serving=self.serving,
            registry=self.registry,
            sandbox=self.sandbox,
            clock=self.clock,
            wait_seconds=0,
        )
        return self.service

    def choose_frontier(self, model_id: str | None = FRONTIER) -> None:
        self.service.runs.set_line_settings(LineSettings(line_id=LINE, frontier_model_id=model_id))

    def test_set(self, cases: int | Sequence[NewCase] = 40, **more: object) -> TestSet:
        if isinstance(cases, int):
            cases = [open_case(number) for number in range(cases)]
        return self.service.test_sets.create(
            line_id=LINE,
            name="Sample claims",
            cases=cases,
            **more,  # type: ignore[arg-type]
        )

    def begin(self, test_set: TestSet, version: str = CANDIDATE, **more: object) -> str:
        return self.service.run(test_set.id, Subject.version(version), **more).id  # type: ignore[arg-type]

    def run(self, test_set: TestSet, version: str = CANDIDATE, **more: object) -> EvaluationRun:
        """Start a run and do it to the end, without the thread."""
        run_id = self.begin(test_set, version, **more)
        self.service.runs.work(run_id)
        return self.service.get_run(run_id)

    def asked(self) -> dict[str, int]:
        """The calls to each model since the last look."""
        found = dict(self.llm.asked)
        self.llm.asked.clear()
        return found
