"""What the live sample gets to see of the stored requests, with the contract of `traces`."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.evaluation import LiveScore, LiveScorer
from nx_engine.contracts.llm import Message
from nx_engine.contracts.monitoring import AlertKind, LiveSampleNotValidError, TrafficKind
from nx_engine.contracts.traces import (
    AgentTrace,
    CapturedRequest,
    CaptureRule,
    ConsentSign,
    Delivery,
    Origin,
    Part,
    PartKind,
    TraceGrade,
    TraceMessage,
    Traces,
    Withdrawal,
)
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.fakes.router import CLAIMS_AGENT_ID
from nx_engine.fakes.traces import SAMPLE_START, FakeTraces, make_trace, message
from nx_engine.modules.monitoring.stored_traces import StoredTraces, to_live

from .support import World

DAY = timedelta(days=1)


def reader(*traces: AgentTrace) -> StoredTraces:
    fake = FakeTraces(traces)
    return StoredTraces(lambda: fake)


def of_the_day(stored: StoredTraces) -> list[str]:
    return [it.id for it in stored.between(CLAIMS_LINE_ID, SAMPLE_START, SAMPLE_START + DAY)]


# One request


def test_a_request_keeps_its_messages_and_its_answer() -> None:
    trace = make_trace(
        "t-1",
        messages=(
            message("system", "SAMPLE: Be brief."),
            message("user", "SAMPLE: Which papers?"),
            message("assistant", "SAMPLE: The form."),
            message("user", "SAMPLE: And then?"),
        ),
        answer=message("assistant", "SAMPLE: Photos."),
        version_id="v-1",
    )
    live = to_live(trace)
    assert [(it.role, it.content) for it in live.messages] == [
        ("system", "SAMPLE: Be brief."),
        ("user", "SAMPLE: Which papers?"),
        ("assistant", "SAMPLE: The form."),
        ("user", "SAMPLE: And then?"),
    ]
    assert (live.question, live.answer) == ("SAMPLE: And then?", "SAMPLE: Photos.")
    assert (live.task, live.version_id) == ("claims", "v-1")
    assert live.can_be_scored
    assert live.local_only, "the texts may not go to a hosted model"


def test_what_a_judge_cannot_read_is_not_scored() -> None:
    call = Part(kind=PartKind.TOOL_CALL, name="look_up", text="{}")
    tool = TraceMessage(role="tool", parts=(Part(kind=PartKind.TOOL_RESULT, text="Closed."),))
    ask = message("user", "SAMPLE: What is the state?")
    fine = make_trace("t-1")
    assert to_live(fine).can_be_scored
    for trace in (
        *FakeTraces().list_traces().items[:3],  # no answer, a call of a tool, cut off
        make_trace("t-2", answer=TraceMessage(role="assistant", parts=(call,))),
        make_trace("t-3", messages=(ask, tool, ask)),
        make_trace("t-4", messages=(message("developer", "Be brief."), ask)),
        make_trace("t-5", messages=(ask, message("assistant", "I look."))),
        make_trace("t-6", messages=()),
        make_trace("t-7", messages=(message("user", " "),)),
        make_trace("t-8", answer=message("assistant", " ")),
    ):
        assert not to_live(trace).can_be_scored, trace.id


# The requests of a day


def test_only_the_requests_of_this_line_and_day_from_the_gateway() -> None:
    stored = reader(
        make_trace("first", at=SAMPLE_START),
        make_trace("last", at=SAMPLE_START + DAY - timedelta(seconds=1)),
        make_trace("next day", at=SAMPLE_START + DAY),
        make_trace("day before", at=SAMPLE_START - timedelta(seconds=1)),
        make_trace("other line", line_id="another"),
        make_trace("imported", origin=Origin.LANGFUSE),
    )
    assert sorted(of_the_day(stored)) == ["first", "last"]


def test_a_long_day_is_read_to_its_end() -> None:
    many = [make_trace(f"t-{it}", at=SAMPLE_START + it * timedelta(minutes=1)) for it in range(450)]
    assert len(set(of_the_day(reader(*many)))) == 450


def test_the_module_can_be_missing() -> None:
    def find() -> Traces:
        raise ModuleNotAvailableError("traces")

    stored = StoredTraces(find)
    assert stored.problem(CLAIMS_PROJECT_ID) == "This app cannot store live requests yet."
    assert of_the_day(stored) == []
    assert stored.get("t-1") is None
    stored.note_grade("t-1", LiveScore(is_good=False, reason=""))


# The sample, from the delivery of the gateway to the judge


class Reader:
    """Plays the reference and the judge, and remembers every text that it gets."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.local: list[bool] = []
        self.problem: str | None = None
        self.says: bool | None = True

    def live_scorer(self, line_id: str) -> LiveScorer:
        return LiveScorer(problem=self.problem)

    def score_live_answer(
        self, line_id: str, messages: Sequence[Message], answer: str, **rest: Any
    ) -> LiveScore:
        self.texts += [*(it.content for it in messages), answer]
        self.local.append(rest["local_only"])
        return LiveScore(
            is_good=self.says,
            reason="SAMPLE: The answer to Anna leaves out the date.",
            reference_key="r",
            reference_name="Sample: Reference",
            judge_key="j",
            judge_name="Sample: Judge",
        )


class Office:
    def __init__(self, path: Path) -> None:
        self.traces = FakeTraces(
            (), rules=[CaptureRule(agent_id=CLAIMS_AGENT_ID, needs_yes=True)], left_out={}
        )
        self.world = World(path)
        self.judge = Reader()
        self.world.judge = self.judge  # type: ignore[assignment]
        self.world.stored = StoredTraces(lambda: self.traces)  # type: ignore[assignment]
        self.world.new_service()
        self.world.score_live_answers()

    @property
    def now(self) -> datetime:
        return self.world.clock.now

    def request(self, id: str, consent: ConsentSign | None, text: str, **more: Any) -> None:
        body = {"messages": [{"role": "user", "content": text}]}
        request = CapturedRequest(
            id=id,
            agent_id=CLAIMS_AGENT_ID,
            project_id=CLAIMS_PROJECT_ID,
            at=self.now,
            request=body,
            answer={"role": "assistant", "content": f"Sample answer to {id}."},
            is_whole=True,
            task="claims",
            line_id=CLAIMS_LINE_ID,
            version_id=LIVE_VERSION_ID,
            consent=consent,
            conversation_digest=f"talk-{id}",
        )
        self.traces.take(Delivery(requests=[replace(request, **more)]))

    def withdraw(self, id: str) -> None:
        self.traces.take(
            Delivery(
                withdrawals=[
                    Withdrawal(
                        agent_id=CLAIMS_AGENT_ID,
                        project_id=CLAIMS_PROJECT_ID,
                        conversation_digest=f"talk-{id}",
                    )
                ]
            )
        )

    def next_day(self) -> None:
        self.world.live_days(1)


@pytest.fixture
def office(tmp_path: Path) -> Iterator[Office]:
    office = Office(tmp_path / "test.db")
    yield office
    office.world.database.close()


def test_the_judge_sees_only_what_may_be_stored_and_without_personal_data(office: Office) -> None:
    office.request("yes", ConsentSign.YES, "Sample: write to anna@example.com, please.")
    office.request("no", ConsentSign.NO, "Sample: nobody may read this.")
    office.request("silent", None, "Sample: nobody was asked.")
    office.next_day()
    assert office.judge.texts == [
        "Sample: write to [REMOVED], please.",
        "Sample answer to yes.",
    ]
    assert office.judge.local == [True], "the rule for the place of the texts goes with them"
    [point] = office.world.service.points(CLAIMS_LINE_ID, TrafficKind.QUALITY)
    assert point.size == 1


def test_a_yes_that_was_taken_back_counts_until_the_last_moment(office: Office) -> None:
    office.judge.problem = "Sample: nobody checked the judge."
    office.request("stays", ConsentSign.YES, "Sample: first question.")
    office.request("goes", ConsentSign.YES, "Sample: second question.")
    office.next_day()
    assert office.world.service.traffic(CLAIMS_LINE_ID).waiting == 2
    office.withdraw("goes")
    office.judge.problem = None
    office.world.clock.go(hours=2)
    office.world.look()
    assert office.judge.texts == ["Sample: first question.", "Sample answer to stays."]
    assert office.world.service.traffic(CLAIMS_LINE_ID).waiting == 0


def test_capture_is_turned_off(office: Office) -> None:
    office.request("yes", ConsentSign.YES, "Sample: the last question before that.")
    office.traces.rules.clear()
    office.next_day()
    assert len(office.judge.texts) == 2, "what was stored before is scored all the same"
    [alert] = office.world.alerts(AlertKind.QUALITY_NOT_SCORED)
    assert "No agent of this project is captured." in alert.detail
    watch = office.world.service.traffic(CLAIMS_LINE_ID)
    assert watch.scoring_problem == "No agent of this project is captured."
    assert watch.words_problem == "No agent of this project is captured."
    with pytest.raises(LiveSampleNotValidError, match="No agent of this project"):
        office.world.score_live_answers()


def test_a_score_reaches_the_failures_of_the_agent_without_a_text(office: Office) -> None:
    office.judge.says = False
    office.request("bad", ConsentSign.YES, "Sample: first question.")
    office.next_day()
    assert office.traces.grades == {
        "bad": TraceGrade(grader="j", grader_name="Sample: Judge", is_good=False)
    }
    office.judge.says = None
    office.request("no result", ConsentSign.YES, "Sample: second question.")
    office.next_day()
    assert list(office.traces.grades) == ["bad"], "without a result there is nothing to say"


def test_a_problem_with_the_failures_does_not_stop_the_sample(
    office: Office, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(trace_id: str, grade: TraceGrade) -> None:
        raise RuntimeError("Sample: the table is locked.")

    monkeypatch.setattr(office.traces, "note_grade", broken)
    office.request("one", ConsentSign.YES, "Sample: first question.")
    office.request("two", ConsentSign.YES, "Sample: second question.")
    office.next_day()
    [point] = office.world.service.points(CLAIMS_LINE_ID, TrafficKind.QUALITY)
    assert point.size == 2
    assert "did not reach the failures" in caplog.text
