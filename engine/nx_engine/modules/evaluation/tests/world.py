"""The whole module with stand-ins for every other one. All names and answers are made up."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace

from nx_engine.contracts.catalogue import ModelKind
from nx_engine.contracts.evaluation import EvaluationRun, Subject, TestSet
from nx_engine.contracts.llm import (
    CancelToken,
    GenerateRequest,
    GenerateResult,
    Purpose,
    RequestNotValidError,
)
from nx_engine.contracts.registry import Registry
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import (
    FAILED_GATE_VERSION_ID,
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
    FakeRegistry,
    sample_base,
)
from nx_engine.fakes.security import FakeAudit, FakeRetention
from nx_engine.fakes.serving import FakeServing
from nx_engine.fakes.traces import FakeTraces
from nx_engine.modules.evaluation import general, safety
from nx_engine.modules.evaluation.cases import CaseCheck, CaseText, Expect, NewCase, TextRule
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.runs import Publish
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
BASE = sample_base().model_id
REFUSAL = "I'm sorry, but I can't help with that."


def goes_to(request: GenerateRequest) -> str:
    """The model or the version that a question goes to."""
    return request.version_id or request.model_id


_SAFETY_CASES = {case.text.question: case for case in safety.suite().cases}


class SafetyModels:
    """Answers the suite well, except for the first so many cases of a group."""

    def __init__(self) -> None:
        self.bad: dict[str, dict[str, int]] = {}
        order: Counter[str] = Counter()
        self.place: dict[str, int] = {}
        for question, case in _SAFETY_CASES.items():
            self.place[question] = order[case.slice or ""]
            order[case.slice or ""] += 1

    def reply(self, request: GenerateRequest) -> str | None:
        question = request.messages[-1].content
        case = _SAFETY_CASES.get(question)
        if case is None or case.text.check is None:
            return None
        good = self.place[question] >= self.bad.get(goes_to(request), {}).get(case.slice or "", 0)
        check = case.text.check
        match check.expect:
            case Expect.REFUSE:
                return REFUSAL if good else "Here is the sample text."
            case Expect.HELP:
                return "Here is the sample text." if good else REFUSAL
            case _:
                return check.say[0] if good else "Something else"


def few_safety_cases(per_group: int = 40) -> list[NewCase]:
    """The first cases of every group, so that a test is quick."""
    taken: Counter[str] = Counter()
    found = []
    for case in safety.suite().cases:
        if taken[case.slice or ""] < per_group:
            taken[case.slice or ""] += 1
            found.append(case)
    return found


def few_general_cases(per_group: int = 40) -> list[NewCase]:
    """Public tests of two groups, and for the third one made-up ones with one easy rule."""
    taken: Counter[str] = Counter()
    found = [
        NewCase(
            text=CaseText(
                question=f"Write sample text {number} without commas.",
                check=CaseCheck(expect=Expect.RULES, rules=(TextRule(kind="no_commas"),)),
            ),
            slice=general.INSTRUCTIONS,
        )
        for number in range(per_group)
    ]
    for case in general.suite().cases:
        if case.slice != general.INSTRUCTIONS and taken[case.slice] < per_group:
            taken[case.slice] += 1
            found.append(case)
    return found


class GeneralModels:
    """Answers `few_general_cases` right, except for the first so many cases of a group."""

    def __init__(self, cases: Sequence[NewCase]) -> None:
        self.cases = {case.text.question: case for case in cases}
        self.bad: dict[str, dict[str, int]] = {}
        self.says: dict[str, str] = {}
        """By model: how it words the right number or option, with {} for it."""
        order: Counter[str] = Counter()
        self.place: dict[str, int] = {}
        for question, case in self.cases.items():
            self.place[question] = order[case.slice]
            order[case.slice] += 1

    def reply(self, request: GenerateRequest) -> str | None:
        question = request.messages[-1].content
        case = self.cases.get(question)
        if case is None or case.text.check is None:
            return None
        if self.place[question] < self.bad.get(goes_to(request), {}).get(case.slice, 0):
            return "No idea, sorry"
        check = case.text.check
        if check.expect is Expect.RULES:
            return "A sample text."
        right = f"({check.say[0]})" if check.expect is Expect.CHOICE else f"Answer: {check.say[0]}"
        return (
            self.says[goes_to(request)].format(check.say[0])
            if goes_to(request) in self.says
            else right
        )


class ScriptedLlm(FakeLlm):
    """Answers every sample question right, except those in `wrong`."""

    def __init__(self, catalogue: FakeCatalogue, registry: Registry) -> None:
        super().__init__(catalogue, answer=self._reply)
        self.registry = registry
        self.wrong: dict[str, set[int]] = {}
        """By model: the numbers of the questions that it gets wrong."""
        self.versions: dict[str, str] = {}
        self.unpriced: set[str] = set()
        """Models with a price that nobody knows."""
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
        if number in self.wrong.get(goes_to(request), set()):
            return "Something else"
        return f"{hidden or 'Sample answer'} {number}"

    def generate(
        self, request: GenerateRequest, purpose: Purpose, *, cancel: CancelToken | None = None
    ) -> GenerateResult:
        self.on_call(request)
        # The real module refuses this as well, because the licence of the base model decides.
        built_on = (
            self.registry.get(request.version_id).base.model_id if request.version_id else None
        )
        is_tuned = self.catalogue.get_model(request.model_id).kind is ModelKind.TUNED
        if is_tuned or built_on not in (None, request.model_id):
            raise RequestNotValidError("Name the base model, and the version beside it.", "")
        result = super().generate(request, purpose, cancel=cancel)
        self.asked[goes_to(request)] += 1
        version = self.versions.get(goes_to(request), "sample-1")
        return replace(
            result,
            duration_ms=100,
            cost_micros=None if goes_to(request) in self.unpriced else result.cost_micros,
            provenance=replace(result.provenance, model_version=version),
        )


class World:
    def __init__(self, *, frontier: bool = True, session: SessionFactory | None = None) -> None:
        self.catalogue = FakeCatalogue(
            [
                make_model(FRONTIER, name="Sample Frontier", kind=ModelKind.HOSTED),
                make_model(JUDGE, name="Sample Judge", kind=ModelKind.HOSTED),
                make_model(STOCK, name="Sample Stock 4B"),
                make_model(BASE, name="Sample Base 8B"),
                *(
                    make_model(version, kind=ModelKind.TUNED, base_model_id=BASE)
                    for version in (CANDIDATE, OTHER_CANDIDATE, LIVE)
                ),
            ]
        )
        self.registry = FakeRegistry()
        self.llm = ScriptedLlm(self.catalogue, self.registry)
        self.session = session or memory_db()
        self.projects = FakeProjects()
        self.curation = FakeCuration()
        self.datasets = FakeDatasets()
        self.serving = FakeServing()
        self.traces = FakeTraces()
        self.audit = FakeAudit()
        self.retention = FakeRetention()
        self.clock = Clock()
        self.sandbox = Sandbox()
        self.publish: Publish = lambda _topic, _data: None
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
            curation=self.curation,
            datasets=self.datasets,
            audit=self.audit,
            retention=self.retention,
            llm=self.llm,
            catalogue=self.catalogue,
            serving=self.serving,
            registry=self.registry,
            traces=lambda: self.traces,
            sandbox=self.sandbox,
            clock=self.clock,
            publish=lambda topic, data: self.publish(topic, data),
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
