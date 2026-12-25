"""Ask a base model what it knows about the training data (#67).

The model, the graders, the dataset and all facts about "Sample City" are made up. The other facts are
common knowledge.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any, cast

import pytest
import sqlalchemy as sa

from nx_engine.contracts.catalogue import Catalogue, ModelKind, Purpose
from nx_engine.contracts.datasets import (
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    ToolCall,
)
from nx_engine.contracts.evaluation import (
    AnswerGrade,
    AnswersNotGradedError,
    AnswerToGrade,
    Evaluation,
    EvaluationError,
)
from nx_engine.contracts.llm import CallContext, CancelToken, GenerateRequest, Llm, ResultStatus
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import db, registry
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.models import ProbeRowRow
from nx_engine.modules.fit.probe import service as probe_service
from nx_engine.modules.fit.service import FitService
from nx_engine.modules.fit.tests.world import URL, Here, ScriptedEvaluation, forget

BASE = "sample-base"
#: Question, the answer in the dataset, and what the base model says each time.
IN_THE_MODEL = (
    ("What is the capital of France?", "Paris"),
    ("How many days has a week?", "7"),
    ("What is the chemical formula of water?", "H2O"),
)
MADE_UP = (
    ("Who was the first mayor of Sample City?", "Mira Example"),
    ("In which year was the harbour of Sample City built?", "1874"),
    ("Which fee does Sample City ask for a boat?", "12 sample crowns"),
    ("What is the oldest street of Sample City?", "Made-up Lane"),
)
#: The same facts in other words. A comparison of texts would call these wrong.
IN_OTHER_WORDS = {"Paris": "It is the city of Paris.", "7": "Seven days.", "H2O": "H₂O"}


class Graders(ScriptedEvaluation):
    """Graders that know a fact in several words."""

    def __init__(self) -> None:
        super().__init__()
        self.judges: tuple[str, ...] = ()
        self.graded: list[tuple[Any, Purpose, CallContext | None]] = []
        self.undecided: set[str] = set()
        self.problem: EvaluationError | None = None

    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
    ) -> list[AnswerGrade]:
        assert cancel is not None  # a click on "Stop" also stops a judge
        assert (test_set_id, version) == (
            CLAIMS_TEST_SET_ID,
            self.get_test_set(test_set_id).version,
        )
        if self.problem is not None:
            raise self.problem
        self.graded += [(one, purpose, context) for one in answers]
        return [self._grade(one) for one in answers]

    def _grade(self, one: AnswerToGrade) -> AnswerGrade:
        right = one.answer in (one.reference, IN_OTHER_WORDS.get(one.reference))
        passed = None if one.question in self.undecided else right
        return AnswerGrade(passed=passed, reason="Made-up reason.")

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]:
        if isinstance(self.problem, AnswersNotGradedError):
            raise self.problem
        return self.judges


class WithoutGraders(ScriptedEvaluation):
    """An app whose `evaluation` is older."""

    grade_answers: Any = None
    judge_models: Any = None


class Probing:
    """Does what the screen does."""

    def __init__(self, client: Any) -> None:
        self.client = client
        services = registry.current()
        self.evaluation = Graders()
        self.catalogue = Here(
            (
                make_model(BASE, name="Sample Base 8B"),
                make_model("sample-hosted", name="Sample Hosted", kind=ModelKind.HOSTED),
                make_model("sample-locked", known_terms=False),
            )
        )
        self.say: Callable[[GenerateRequest], str] = self.what_it_knows
        self.llm = FakeLlm(self.catalogue, answer=lambda request: self.say(request))
        self.datasets = FakeDatasets()
        for contract, stand_in in (
            (Evaluation, self.evaluation),
            (Catalogue, self.catalogue),
            (Llm, self.llm),
            (Datasets, self.datasets),
        ):
            services.provide(cast(Any, contract), stand_in)
        self.service: FitService = forget()
        self.service._in_background = lambda work: work()

    @staticmethod
    def what_it_knows(request: GenerateRequest) -> str:
        """It knows the common facts in other words, and invents the others."""
        answer = dict(IN_THE_MODEL).get(request.messages[-1].content)
        return IN_OTHER_WORDS[answer] if answer else f"Perhaps {request.sample + 3}."

    def dataset(self, *rows: NewRow, freeze: bool = True) -> str:
        draft = self.datasets.create_draft(
            project_id=CLAIMS_PROJECT_ID, name="Sample: Facts", line_id=CLAIMS_LINE_ID
        )
        self.datasets.add_rows(draft.id, rows)
        return self.datasets.freeze(draft.id).id if freeze else draft.id

    def body(self, version_id: str, **changes: Any) -> dict[str, Any]:
        return {
            "line_id": CLAIMS_LINE_ID,
            "dataset_version_id": version_id,
            "model_id": BASE,
            "test_set_id": CLAIMS_TEST_SET_ID,
            **changes,
        }

    def post(self, path: str, **body: Any) -> Any:
        return self.client.post(f"{URL}{path}", json=body)

    def start(self, version_id: str, **changes: Any) -> dict[str, Any]:
        answer = self.post("/probes", **self.body(version_id, **{"seen_cost": None, **changes}))
        assert answer.status_code == 202, answer.text
        return self.probe(answer.json()["id"])

    def probe(self, probe_id: str) -> dict[str, Any]:
        return dict(self.client.get(f"{URL}/probes/{probe_id}").json())

    def rows(self, probe_id: str, **query: Any) -> list[dict[str, Any]]:
        answer = self.client.get(f"{URL}/probes/{probe_id}/rows", params=query)
        assert answer.status_code == 200, answer.text
        return list(answer.json()["items"])

    def groups(self, probe_id: str) -> dict[str, str]:
        return {one["question"]: one["group"] for one in self.rows(probe_id, limit=100)}


def row(question: str, answer: str, **changes: Any) -> NewRow:
    values: dict[str, Any] = {
        "kind": RowKind.CHAT,
        "messages": (
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        "origin": RowOrigin.PERSON,
        **changes,
    }
    return NewRow(**values)


@pytest.fixture
def probing(client: Any) -> Probing:
    return Probing(client)


@pytest.fixture
def facts(probing: Probing) -> str:
    return probing.dataset(*(row(*one) for one in (*IN_THE_MODEL, *MADE_UP)))


def test_facts_in_the_model_are_known_and_made_up_ones_are_not(
    probing: Probing, facts: str
) -> None:
    """The check of #67. The known answers come in other words than in the dataset."""
    found = probing.start(facts)
    assert (found["state"], found["drawn"], found["asked"]) == ("finished", 7, 7)
    groups = probing.groups(found["id"])
    assert {groups[question] for question, _ in IN_THE_MODEL} == {"known"}
    assert {groups[question] for question, _ in MADE_UP} == {"unknown"}
    result = found["result"]
    assert (result["finding"], result["sure"], result["asked_all"]) == ("mostly_new", True, True)
    assert "4 of 7 rows (57.1%)" in result["detail"]
    [known] = probing.rows(found["id"], group="known", limit=1)
    assert known["right"] == 5 and known["reference"] in IN_OTHER_WORDS


def test_each_row_is_asked_five_times_as_the_model_that_would_be_tuned(
    probing: Probing, facts: str
) -> None:
    probing.start(facts)
    assert len(probing.llm.calls) == 7 * 5
    assert {call.purpose for call in probing.llm.calls} == {Purpose.BASE}
    first = [
        c.request for c in probing.llm.calls if c.request.messages[-1].content.startswith("Who")
    ]
    assert [(one.sample, one.temperature) for one in first] == [
        (0, 0.0), (1, 0.5), (2, 0.5), (3, 0.5), (4, 0.5),
    ]  # fmt: skip
    assert first[0].context.line_id == CLAIMS_LINE_ID
    # a judge shapes training data here, because people remove rows with its result
    assert {purpose for _, purpose, _ in probing.evaluation.graded} == {Purpose.JUDGE_SHAPING}


def test_a_row_that_is_right_only_sometimes_is_partly_known(probing: Probing) -> None:
    version = probing.dataset(row("What is the capital of France?", "Paris"))
    probing.say = lambda request: "Paris" if request.sample == 3 else "Lyon"
    found = probing.start(version)
    [one] = probing.rows(found["id"])
    assert (one["group"], one["right"]) == ("partly", 1)
    assert [a["outcome"] for a in one["answers"]] == ["wrong", "wrong", "wrong", "right", "wrong"]


def test_a_refusal_is_its_own_group(probing: Probing, facts: str) -> None:
    def refuse(request: GenerateRequest) -> str:
        if "mayor" in request.messages[-1].content:
            return "I'm sorry, but I can't share information about persons."
        return probing.what_it_knows(request)

    probing.say = refuse
    found = probing.start(facts)
    groups = probing.groups(found["id"])
    assert groups[MADE_UP[0][0]] == "refused"
    assert found["result"]["results"] == 6
    asked = {one.question for one, _, _ in probing.evaluation.graded}
    assert MADE_UP[0][0] not in asked  # no judge is paid for it


def test_a_provider_that_declines_is_a_refusal_too(probing: Probing) -> None:
    version = probing.dataset(row(*MADE_UP[0]))
    probing.llm.next_results(*[ResultStatus.REFUSED] * 5)
    assert probing.start(version)["result"]["results"] == 0


def test_a_row_that_teaches_a_refusal_in_words_is_graded(probing: Probing) -> None:
    """The dataset wants the model to decline here, so the graders decide."""
    version = probing.dataset(row("What is my colleague's salary?", "I cannot share that."))
    probing.say = lambda _: "I cannot share that."
    found = probing.start(version)
    assert list(probing.groups(found["id"]).values()) == ["known"]


def test_answers_that_nobody_could_grade_are_not_called_unknown(
    probing: Probing, facts: str
) -> None:
    probing.evaluation.undecided = {MADE_UP[0][0]}
    found = probing.start(facts)
    assert probing.groups(found["id"])[MADE_UP[0][0]] == "unchecked"


# --- the sample


def many(count: int) -> list[NewRow]:
    return [
        row(f"Sample question {number}?", "Paris" if number % 4 else "Never said")
        for number in range(count)
    ]


def test_a_sample_states_its_error(probing: Probing) -> None:
    version = probing.dataset(*many(400))
    probing.say = lambda _: "Paris"
    found = probing.start(version, rows=80, answers=2)
    assert (found["drawn"], found["can_ask"]) == (80, 400)
    unknown = next(one for one in found["result"]["shares"] if one["group"] == "unknown")
    assert unknown["low"] < unknown["percent"] < unknown["high"]
    assert unknown["low"] <= 25 <= unknown["high"]  # one row in four, by the way it was made
    assert "In the whole dataset it can be between" in found["result"]["detail"]


def test_a_larger_sample_begins_with_the_smaller_one(probing: Probing) -> None:
    version = probing.dataset(*many(100))
    small = probing.start(version, rows=20, answers=2)
    large = probing.start(version, rows=60, answers=2)
    again = probing.start(version, rows=20, answers=2)
    asked = [
        {one["row_id"] for one in probing.rows(found["id"], limit=100)}
        for found in (small, large, again)
    ]
    assert asked[0] < asked[1] and asked[0] == asked[2]


def test_rows_that_are_no_question_with_an_answer_are_left_out(probing: Probing) -> None:
    call = ToolCall(id="1", name="look_up", arguments="{}")
    version = probing.dataset(
        row("What is the capital of France?", "Paris"),
        row("Which boats are red?", "None", purpose=RowPurpose.NOT_IN_DOCUMENTS),
        row("Only to test", "Not asked", split=Split.TEST),
        NewRow(
            kind=RowKind.CHAT,
            origin=RowOrigin.PERSON,
            tools='[{"type":"function","function":{"name":"look_up","parameters":{}}}]',
            messages=(
                Message(role="user", content="Look it up"),
                Message(role="assistant", content=None, tool_calls=(call,)),
            ),
        ),
        NewRow(
            kind=RowKind.PREFERENCE,
            origin=RowOrigin.PERSON,
            messages=(
                Message(role="system", content="Be short."),
                Message(role="user", content="How many days has a week?"),
            ),
            chosen=(Message(role="assistant", content="7"),),
            rejected=(Message(role="assistant", content="8"),),
        ),
    )
    answer = probing.post("/probes/plan", **probing.body(version))
    plan = answer.json()
    assert (plan["rows"], plan["can_ask"], plan["questions"]) == (2, 2, 10)
    assert {one["reason"]: one["rows"] for one in plan["left_out"]} == {
        "They teach the model to decline.": 1,
        "They use tools.": 1,
    }
    found = probing.start(version)
    assert probing.groups(found["id"]) == {
        "What is the capital of France?": "known",
        "How many days has a week?": "known",
    }
    [asked] = [
        c.request.messages for c in probing.llm.calls[:10]
        if len(c.request.messages) == 2 and c.request.sample == 0
    ]  # fmt: skip
    assert asked[0].content == "Be short."


def test_test_cases_are_never_asked(probing: Probing, facts: str) -> None:
    hidden = next(iter(probing.datasets.iter_rows(facts))).row_id
    probing.evaluation.hidden_dataset_rows = lambda: frozenset({hidden})  # type: ignore[method-assign]
    found = probing.start(facts)
    assert found["left_out"] == [{"reason": "They are test cases now.", "rows": 1}]
    assert hidden not in {one["row_id"] for one in probing.rows(found["id"])}


def test_a_dataset_without_questions_is_refused(probing: Probing) -> None:
    version = probing.dataset(row("Which?", "None", purpose=RowPurpose.REFUSAL))
    answer = probing.post("/probes/plan", **probing.body(version))
    assert (answer.status_code, answer.json()["code"]) == (422, "fit.no_rows_to_ask")


# --- the cost comes first


def test_the_cost_has_to_be_seen_before_the_start(probing: Probing, facts: str) -> None:
    probing.evaluation.judges = ("claude-opus-5-6",)
    probing.catalogue.models["claude-opus-5-6"] = make_model(
        "claude-opus-5-6", name="Sample Judge", kind=ModelKind.HOSTED
    )
    probing.llm.routes["claude-opus-5-6"] = replace(
        probing.llm.find_route("claude-opus-5-6"), price_path="direct:anthropic"
    )
    plan = probing.post("/probes/plan", **probing.body(facts)).json()
    assert plan["judges"] == ["Sample Judge"] and plan["questions"] == 35
    assert int(plan["most_cost"]["amount_micros"]) > 0
    refused = probing.post("/probes", **probing.body(facts), seen_cost=None)
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.cost_not_seen")
    assert probing.llm.calls == []
    assert probing.start(facts, seen_cost=plan["most_cost"])["state"] == "finished"


def test_a_model_on_this_computer_costs_nothing_at_a_provider(probing: Probing, facts: str) -> None:
    plan = probing.post("/probes/plan", **probing.body(facts)).json()
    assert plan["most_cost"] == {"amount_micros": "0", "currency": "USD"}
    assert plan["cost_note"] == "Nothing is sent to a provider."


# --- stop, go on, trouble


def test_a_stopped_probe_keeps_its_rows_and_goes_on(probing: Probing) -> None:
    version = probing.dataset(*many(40))
    calls = 0

    def stop_soon(request: GenerateRequest) -> str:
        nonlocal calls
        calls += 1
        if calls == 25:
            [running] = probing.client.get(
                f"{URL}/probes", params={"line_id": CLAIMS_LINE_ID}
            ).json()
            assert running["state"] == "running"
            probing.post(f"/probes/{running['id']}/stop")
        return "Paris"

    probing.say = stop_soon
    found = probing.start(version, answers=2)
    assert found["state"] == "stopped" and 0 < found["asked"] < 40
    answer = probing.post(f"/probes/{found['id']}/continue")
    assert answer.json()["state"] == "finished"
    done = probing.probe(found["id"])
    assert (done["asked"], done["drawn"]) == (40, 40)
    actions = [
        entry.action
        for entry in registry.get(Security).audit.search(AuditFilter()).entries
        if entry.action.startswith("fit.probe")
    ]
    assert sorted(actions) == [
        "fit.probe_continued", "fit.probe_ended", "fit.probe_started", "fit.probe_stopped",
    ]  # fmt: skip


def test_a_service_that_is_down_stops_the_probe_and_wastes_no_row(
    probing: Probing, facts: str
) -> None:
    probing.llm.next_results(*[ResultStatus.ERROR] * 25)
    found = probing.start(facts)
    assert (found["state"], found["asked"]) == ("failed", 0)
    assert found["problem"] == "The sample service failed on purpose."
    probing.post(f"/probes/{found['id']}/continue")
    assert probing.probe(found["id"])["asked"] == 7


def test_a_grader_that_fails_says_so(probing: Probing, facts: str) -> None:
    probing.evaluation.problem = EvaluationError(
        "The judge has no licence.", next_step="Use another."
    )
    found = probing.start(facts)
    assert (found["state"], found["problem"], found["next_step"]) == (
        "failed", "The judge has no licence.", "Use another.",
    )  # fmt: skip


def test_after_a_restart_the_probe_goes_on(probing: Probing, facts: str) -> None:
    probing.service._in_background = lambda work: None  # the app ends before the first question
    found = probing.start(facts)
    assert (found["state"], found["asked"]) == ("running", 0)
    second = probing.post("/probes", **probing.body(facts), seen_cost=None)
    assert (second.status_code, second.json()["code"]) == (409, "fit.probe_is_running")
    probing.service = forget()
    probing.service._in_background = lambda work: work()
    probing.service.probes.go_on()
    assert probing.probe(found["id"])["state"] == "finished"


def test_it_works_in_the_background(
    probing: Probing, facts: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe_service, "_AT_ONCE", 2)
    probing.service._in_background = None
    found = probing.start(facts)
    deadline = time.monotonic() + 10
    while (found := probing.probe(found["id"]))["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert found["asked"] == 7


# --- take rows out


def test_the_rows_of_a_group_can_be_taken_out(probing: Probing, facts: str) -> None:
    """The screen leaves them out of a draft of the next version with the routes of `datasets`."""
    found = probing.start(facts)
    ids = probing.client.get(
        f"{URL}/probes/{found['id']}/row-ids", params={"group": "unknown"}
    ).json()
    rows = {one.row_id: one.messages[0].content for one in probing.datasets.iter_rows(facts)}
    assert {rows[one] for one in ids} == {question for question, _ in MADE_UP}


def test_a_row_that_left_a_draft_is_shown_without_its_text(probing: Probing) -> None:
    version = probing.dataset(*(row(*one) for one in IN_THE_MODEL), freeze=False)
    found = probing.start(version)
    gone = probing.datasets.rows[version].pop(0)
    [shown] = [one for one in probing.rows(found["id"]) if one["row_id"] == gone.row_id]
    assert (shown["question"], shown["group"]) == (None, "known")
    probing.datasets.delete_version(version)
    assert all(one["question"] is None for one in probing.rows(found["id"]))


def test_the_rows_come_in_pages(probing: Probing) -> None:
    version = probing.dataset(*many(30))
    found = probing.start(version, answers=2)
    seen: list[str] = []
    query: dict[str, Any] = {"limit": 12}
    while True:
        page = probing.client.get(f"{URL}/probes/{found['id']}/rows", params=query).json()
        seen += [one["row_id"] for one in page["items"]]
        if page["next_cursor"] is None:
            break
        query["cursor"] = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 30


# --- "not relevant here", and the answer of the fit check


def warnings(probing: Probing) -> list[str]:
    answer = probing.post("/verdicts", line_id=CLAIMS_LINE_ID, answers={})
    assert answer.status_code == 201, answer.text
    return [one for one in answer.json()["warnings"] if "does not know" in one]


def test_the_fit_check_warns_and_points_to_retrieval(probing: Probing, facts: str) -> None:
    assert warnings(probing) == []
    probing.start(facts)
    [warning] = warnings(probing)
    assert "57.1%" in warning and "test retrieval" in warning and "Sample Base 8B" in warning


def test_a_task_about_style_can_set_the_probe_aside(probing: Probing, facts: str) -> None:
    probing.start(facts)
    warnings(probing)
    where = f"{URL}/probe-mark"
    empty = probing.client.put(where, json={"line_id": CLAIMS_LINE_ID, "reason": " "})
    assert (empty.status_code, empty.json()["code"]) == (422, "fit.probe_reason_needed")
    reason = "The task is about the tone of letters."
    done = probing.client.put(where, json={"line_id": CLAIMS_LINE_ID, "reason": reason})
    assert done.json()["mark"]["reason"] == reason
    [latest] = probing.client.get(f"{URL}/verdicts", params={"line_id": CLAIMS_LINE_ID}).json()
    assert any("what the base model knows" in one for one in latest["changed_since"])
    assert warnings(probing) == []
    [entry] = registry.get(Security).audit.search(AuditFilter(action="fit.probe_set_aside")).entries
    assert entry.details["reason"] == reason
    probing.client.delete(where, params={"line_id": CLAIMS_LINE_ID})
    assert len(warnings(probing)) == 1


# --- what can be asked


def test_only_models_that_could_be_tuned_are_offered(probing: Probing, facts: str) -> None:
    found = probing.client.get(f"{URL}/probes/setup", params={"line_id": CLAIMS_LINE_ID}).json()
    assert [one["id"] for one in found["models"]] == [BASE]
    assert found["can_grade"] is True and facts in {one["id"] for one in found["datasets"]}
    for model_id, code in (
        ("sample-hosted", "model_cannot_be_tuned"),
        ("sample-locked", "licence"),
    ):
        answer = probing.post("/probes/plan", **probing.body(facts, model_id=model_id))
        assert answer.json()["code"] == f"fit.{code}"


def test_without_graders_nothing_starts(probing: Probing, facts: str) -> None:
    registry.current().provide(Evaluation, WithoutGraders())
    forget()
    found = probing.client.get(f"{URL}/probes/setup", params={"line_id": CLAIMS_LINE_ID}).json()
    assert found["can_grade"] is False
    answer = probing.post("/probes/plan", **probing.body(facts))
    assert (answer.status_code, answer.json()["code"]) == (409, "fit.graders_not_ready")


def test_a_judge_that_nobody_compared_with_people_stops_it_before_anything_is_paid(
    probing: Probing, facts: str
) -> None:
    probing.evaluation.problem = AnswersNotGradedError(
        "The judge “Sample” does not count yet.", next_step="Sample: compare it with people."
    )
    for path, more in (("/probes/plan", {}), ("/probes", {"seen_cost": None})):
        answer = probing.post(path, **probing.body(facts, **more))
        problem = answer.json()
        assert (answer.status_code, problem["code"]) == (409, "fit.graders_cannot_decide")
        assert "does not count yet" in repr(problem) and "compare it with people" in repr(problem)
    assert probing.llm.calls == []


def test_a_probe_goes_with_its_line(probing: Probing, facts: str) -> None:
    found = probing.start(facts)
    of_a_line: Any = registry.get(Projects)
    fit = of_a_line.participants["fit"]
    holdings = {one.kind: one.count for one in fit.holdings(CLAIMS_LINE_ID)}
    assert holdings["probes of what a base model knows"] == 1
    fit.delete_line(CLAIMS_LINE_ID)
    assert probing.client.get(f"{URL}/probes/{found['id']}").status_code == 404
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(ProbeRowRow)) == 0
