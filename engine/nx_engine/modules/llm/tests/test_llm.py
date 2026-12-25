"""The real client: the checks before a call, the results, the records, and the kept answers."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts import serving
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Budget,
    BudgetScope,
    SourceKind,
)
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CallContext,
    CallRefusedError,
    CancelToken,
    EgressRefusedError,
    GenerateResult,
    LicenceRefusedError,
    Llm,
    LlmCallFailedError,
    LocalOnlyError,
    Message,
    ModelNotAvailableError,
    ModelNotReadyError,
    Place,
    RequestNotValidError,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.pricing import Money, TokenUsage
from nx_engine.contracts.registry import TeacherRef
from nx_engine.contracts.security import AuditResult
from nx_engine.contracts.serving import EndpointState, Engine, ModelRef
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.llm.kinds import ConnectionKind
from nx_engine.modules.llm.service import DEFAULT_EMBEDDING_ID

from .contract_suite import SCHEMA, LlmContractSuite
from .stand_in import (
    Reply,
    Request,
    StandIn,
    anthropic_says,
    openai_says,
    refuses,
)
from .support import CLAUDE, OPEN, SECRET_ANSWER, SECRET_PROMPT, SMALL, World, ask

FITS = '{"label": "a", "score": 3}'
JUDGE, TEACHER = Purpose.JUDGE_REPORTING, Purpose.TEACHER


@pytest.fixture
def server() -> Iterator[StandIn]:
    with StandIn(openai_says("Hello there")) as server:
        yield server


class TestRealLlm(LlmContractSuite):
    """The same checks that the fake passes."""

    @pytest.fixture
    def llm(self, world: World) -> Iterator[Llm]:
        def answer(request: Request) -> Reply:
            if request.path.endswith("/embeddings"):
                rows = [
                    {"index": i, "embedding": [float(len(text)), 1.0]}
                    for i, text in enumerate(request.body["input"])
                ]
                return Reply(body={"data": rows, "model": "sample-embedding"})
            return openai_says(FITS if "response_format" in request.body else "Hello there")

        with StandIn(answer=answer) as server:
            world.connect(server, OPEN)
            world.serving.server = server
            yield world.llm

    @pytest.fixture
    def open_id(self) -> str:
        return OPEN

    @pytest.fixture
    def locked_id(self) -> str:
        return CLAUDE


# --- before the call -----------------------------------------------------------


def test_every_call_leaves_a_cost_record_and_two_log_entries(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN)
    context = CallContext(project_id="p1", line_id="l1", job_id="j1", agent="a1")
    result = world.llm.generate(ask(context=context), TEACHER)
    assert result.require_complete().text == "Hello there"
    (entry,) = world.ledger
    assert entry.item == OPEN
    assert entry.path == connection.path == "direct:127.0.0.1"
    assert entry.usage == TokenUsage(11, 7, 0, 0)
    assert (entry.source.kind, entry.source.id) == (SourceKind.JOB, "j1")
    scope = entry.scope
    assert (scope.project_id, scope.line_id, scope.agent_id) == ("p1", "l1", "a1")
    assert scope.activity is Activity.GENERATION
    started, ended = world.calls
    assert (started.result, ended.result) == (AuditResult.STARTED, AuditResult.SUCCEEDED)
    assert started.object_id == OPEN
    assert ended.details["input_tokens"] == 11
    assert ended.details["status"] == "complete"
    assert started.details["call_id"] == ended.details["call_id"]


def test_a_known_price_gives_the_cost(world: World) -> None:
    with StandIn(anthropic_says("Hello")) as server:
        world.connect(server, kind=ConnectionKind.ANTHROPIC)
        result = world.llm.generate(ask(CLAUDE), JUDGE).require_complete()
    (entry,) = world.ledger
    assert entry.path == "direct:anthropic"
    assert entry.scope.activity is Activity.EVALUATION
    assert entry.source.kind is SourceKind.REQUEST
    assert entry.usage == TokenUsage(11, 7, 4, 2)
    assert result.cost_micros is not None
    assert result.cost_micros > 0
    assert result.provenance.model_version == "claude-sample-0001"
    assert result.settings_not_used == ("temperature",)
    assert server.requests[0].headers["x-api-key"] == "sample-key-0001"


def test_a_price_that_nobody_knows_is_never_zero(world: World, server: StandIn) -> None:
    world.connect(server, OPEN)
    assert world.llm.generate(ask(), TEACHER).cost_micros is None


def test_nothing_is_sent_when_the_licence_says_no(world: World) -> None:
    with StandIn(anthropic_says("Hello")) as server:
        world.connect(server, kind=ConnectionKind.ANTHROPIC)
        for purpose in (TEACHER, Purpose.JUDGE_SHAPING):
            with pytest.raises(LicenceRefusedError):
                world.llm.generate(ask(CLAUDE), purpose)
        assert server.requests == []
    assert world.ledger == []


def test_nothing_is_sent_to_an_address_that_nobody_allowed(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, allow_address=False)
    with pytest.raises(EgressRefusedError) as error:
        world.llm.generate(ask(), TEACHER)
    assert error.value.next_step
    assert server.requests == []
    assert world.calls == []


def set_budget(world: World, dollars: str) -> None:
    limit = Money.from_decimal(dollars, "USD")
    budget = Budget(name="Sample", scope=BudgetScope.PROJECT, scope_id="p1", limit=limit)
    world.cost.set_budget(budget, reason="Sample")


def test_nothing_is_sent_when_the_budget_says_no(world: World) -> None:
    with StandIn(anthropic_says("Hello")) as server:
        world.connect(server, kind=ConnectionKind.ANTHROPIC)
        request = ask(CLAUDE, context=CallContext(project_id="p1"))
        set_budget(world, "0.01")
        with pytest.raises(BudgetRefusedError) as error:
            world.llm.generate(request, JUDGE)
        assert error.value.detail
        assert error.value.next_step
        assert server.requests == []
        assert world.calls == []
        set_budget(world, "100")
        assert world.llm.generate(request, JUDGE).status is ResultStatus.COMPLETE
    ((_, state),) = world.cost.budgets(BudgetScope.PROJECT, "p1")
    assert state.held.total_picos == 0
    assert state.spent.total_picos > 0


def test_an_unknown_price_is_refused_where_a_budget_applies(world: World, server: StandIn) -> None:
    world.connect(server, OPEN)
    set_budget(world, "100")
    with pytest.raises(BudgetRefusedError):
        world.llm.generate(ask(context=CallContext(project_id="p1")), TEACHER)
    assert server.requests == []


def test_nothing_is_sent_when_the_log_cannot_be_written(world: World, server: StandIn) -> None:
    world.connect(server, OPEN)
    world.audit.available = False
    with pytest.raises(Exception, match="log"):
        world.llm.generate(ask(), TEACHER)
    assert server.requests == []


def test_a_model_that_nothing_offers(world: World) -> None:
    with pytest.raises(ModelNotAvailableError) as error:
        world.llm.generate(ask(CLAUDE), JUDGE)
    assert "Connections" in error.value.next_step


@pytest.mark.parametrize(
    "changes",
    [
        {"messages": ()},
        {"messages": (Message(role="user", content="a"), Message(role="assistant", content="b"))},
        {"messages": (Message(role="user", content="  "),)},
        {"max_output_tokens": 0},
        {"response_schema": {"type": "sentence"}},
    ],
)
def test_requests_that_no_service_could_answer(world: World, changes: dict[str, Any]) -> None:
    with pytest.raises(RequestNotValidError):
        world.llm.generate(replace(ask(), **changes), TEACHER)


# --- a text that is too long ---------------------------------------------------


def test_near_the_limit_the_model_server_counts(world: World) -> None:
    """The guess lies on both sides of the limit, so the exact number decides."""
    counts = [3000, 4000]

    def answer(request: Request) -> Reply:
        if request.path == "/tokenize":
            return Reply(body={"tokens": [0] * counts.pop(0)})
        return openai_says("Hello")

    text = "word " * 2900  # 14,500 bytes, and the limit is 4,096 tokens
    with StandIn(answer=answer) as server:
        world.serving.server = server
        assert world.llm.generate(ask(SMALL, text), TEACHER).status is ResultStatus.COMPLETE
        with pytest.raises(TextTooLongError) as error:
            world.llm.generate(ask(SMALL, text + "!"), TEACHER)
        assert (error.value.tokens, error.value.limit) == (4000 + 1024, 4096)
        assert [r.path for r in server.requests] == [
            "/tokenize",
            "/v1/chat/completions",
            "/tokenize",
        ]
        assert server.requests[1].body["messages"][0]["content"] == text  # all of it
    assert len(world.ledger) == 1


def test_an_answer_longer_than_the_model_can_write(world: World, server: StandIn) -> None:
    world.connect(server, kind=ConnectionKind.ANTHROPIC)
    with pytest.raises(RequestNotValidError) as error:
        world.llm.generate(ask(CLAUDE, max_output_tokens=10_000_000), JUDGE)
    assert "at most" in error.value.detail


# --- what can go wrong after it was sent ---------------------------------------


def test_error_cut_and_empty_are_three_different_results(world: World) -> None:
    replies = [refuses(400), openai_says("Hel", finish="length"), openai_says("")]
    with StandIn(*replies) as server:
        world.connect(server, OPEN)
        error, cut, empty = (world.llm.generate(ask(), TEACHER) for _ in range(3))
    assert [r.status for r in (error, cut, empty)] == ["error", "cut", "empty"]
    assert error.error is not None
    assert (error.error.code, error.error.http_status) == ("request_not_accepted", 400)
    assert cut.text == "Hel"
    assert empty.text == ""
    for result in (error, cut, empty):
        with pytest.raises(LlmCallFailedError):
            result.require_complete()
    assert len(world.ledger) == 2  # the first was turned down, so it cost nothing
    assert [entry.result for entry in world.calls[1::2]] == ["failed", "succeeded", "succeeded"]


def test_the_words_of_a_service_never_reach_an_error(world: World) -> None:
    """`refuses` repeats the prompt in its message, as some services do."""
    with StandIn(refuses(400)) as server:
        world.connect(server, OPEN)
        result = world.llm.generate(ask(), TEACHER)
    assert SECRET_PROMPT not in repr(result.error)
    assert result.error is not None
    assert "sample_error" in result.error.detail


def test_a_refusal_of_the_model(world: World) -> None:
    with StandIn(openai_says("", finish="content_filter")) as server:
        world.connect(server, OPEN)
        result = world.llm.generate(ask(), TEACHER)
    assert result.status is ResultStatus.REFUSED
    assert result.error is not None
    assert result.error.code == "answer_refused"


def test_what_failed_tries_used_is_recorded(world: World) -> None:
    whole = openai_says("Hello there")
    with StandIn(Reply(pieces=whole.pieces[:2], cut=True), refuses(500), whole) as server:
        world.connect(server, OPEN)
        result = world.llm.generate(ask(), TEACHER)
    assert result.require_complete().usage.attempts == 3
    assert result.usage.estimated
    (entry,) = world.ledger
    assert isinstance(entry.usage, TokenUsage)
    assert entry.usage.requests == 2
    assert entry.usage.input_tokens > 11
    assert entry.usage_estimated


def test_settings_that_the_service_turns_down_are_left_out_and_named(world: World) -> None:
    refusal = refuses(400, "unsupported_parameter", "temperature")
    with StandIn(refusal, openai_says("Hello")) as server:
        world.connect(server, OPEN)
        first = world.llm.generate(ask(), TEACHER)
        second = world.llm.generate(ask(text="Another"), TEACHER)
        assert ["temperature" in r.body for r in server.requests] == [True, False, False]
    assert first.settings_not_used == second.settings_not_used == ("temperature",)


# --- answers with a schema -----------------------------------------------------


def test_an_answer_that_does_not_fit_is_asked_for_again(world: World) -> None:
    with StandIn(
        openai_says("no json"), openai_says('{"label": "c"}'), openai_says(FITS)
    ) as server:
        world.connect(server, OPEN)
        result = world.llm.generate(ask(response_schema=SCHEMA), TEACHER)
        assert result.require_complete().data == {"label": "a", "score": 3}
        last = server.requests[-1].body["messages"]
    assert [message["role"] for message in last] == ["user", "assistant", "user"]
    assert last[1]["content"] == '{"label": "c"}'
    assert "'score' is a required property" in last[2]["content"]
    assert len(world.ledger) == 3
    assert result.usage.attempts == 3


def test_after_a_set_number_of_retries_it_fails_clearly(world: World) -> None:
    with StandIn(openai_says("no json")) as server:
        world.connect(server, OPEN)
        result = world.llm.generate(ask(response_schema=SCHEMA, schema_retries=1), TEACHER)
        assert len(server.requests) == 2
    assert result.status is ResultStatus.INVALID
    assert result.data is None
    assert result.text == "no json"
    assert result.error is not None
    assert result.error.code == "answer_not_in_schema"


def test_a_service_that_takes_no_schema_reads_it_in_the_question(world: World) -> None:
    with StandIn(refuses(400, "invalid_request_error"), openai_says(FITS)) as server:
        world.connect(server, OPEN)
        system = Message(role="system", content="Be short.")
        user = Message(role="user", content="Which?")
        request = replace(ask(response_schema=SCHEMA), messages=(system, user))
        assert world.llm.generate(request, TEACHER).require_complete().data["label"] == "a"
        first, second = (r.body for r in server.requests)
    assert "response_format" in first
    assert "response_format" not in second
    assert [m["role"] for m in second["messages"]] == ["system", "user"]
    assert second["messages"][0]["content"].startswith("Be short.\n\n")
    assert '"label"' in second["messages"][0]["content"]


def test_the_budget_also_counts_for_retries(world: World) -> None:
    with StandIn(anthropic_says("no json", output_tokens=100_000)) as server:
        world.connect(server, kind=ConnectionKind.ANTHROPIC)
        set_budget(world, "1")
        request = ask(CLAUDE, response_schema=SCHEMA, context=CallContext(project_id="p1"))
        result = world.llm.generate(request, JUDGE)
        assert len(server.requests) == 1
    assert result.status is ResultStatus.INVALID
    assert result.error is not None
    assert result.error.code == "llm.budget_refused"


# --- streaming and cancel ------------------------------------------------------


def test_a_stream_hands_over_each_piece_as_it_comes(world: World) -> None:
    whole = openai_says("Hello there")
    with StandIn(Reply(pieces=whole.pieces[:2], hold=True)) as server:
        world.connect(server, OPEN)
        stream = world.llm.stream(ask(), TEACHER)
        assert next(stream).text == "Hello"  # while the service still holds the rest
        stream.close()  # type: ignore[attr-defined]
        assert server.closed_by_client.wait(3)
    (entry,) = world.ledger
    assert entry.usage_estimated
    assert world.calls[-1].details["status"] == "cancelled"


def test_a_stream_with_a_schema_comes_in_one_checked_piece(world: World) -> None:
    with StandIn(openai_says("no json"), openai_says(FITS)) as server:
        world.connect(server, OPEN)
        pieces = list(world.llm.stream(ask(response_schema=SCHEMA), TEACHER))
    assert [piece.text for piece in pieces] == [FITS, ""]
    assert pieces[-1].result is not None
    assert pieces[-1].result.data["score"] == 3


def test_a_stream_raises_a_refusal(world: World) -> None:
    with pytest.raises(LicenceRefusedError):
        next(world.llm.stream(ask(CLAUDE), TEACHER))


def test_a_cancel_stops_the_open_call_and_records_what_was_used(world: World) -> None:
    whole = openai_says("Hello there")
    with StandIn(Reply(pieces=whole.pieces[:2], hold=True)) as server:
        world.connect(server, OPEN)
        cancel = CancelToken()

        def cancel_soon() -> None:
            server.reached.wait(5)
            time.sleep(0.1)
            cancel.cancel()

        threading.Thread(target=cancel_soon).start()
        result = world.llm.generate(ask(), TEACHER, cancel=cancel)
        assert server.closed_by_client.wait(3)
    assert result.status is ResultStatus.CANCELLED
    assert result.text == "Hello"
    (entry,) = world.ledger
    assert isinstance(entry.usage, TokenUsage)
    assert entry.usage.input_tokens > 0
    assert entry.usage.output_tokens > 0
    assert entry.usage_estimated


def test_a_cancel_stops_all_calls_of_a_job(world: World) -> None:
    with StandIn(Reply(hold_first=True)) as server:
        world.connect(server, OPEN, max_parallel=3)
        cancel = CancelToken()

        def cancel_soon() -> None:
            server.reached.wait(5)
            cancel.cancel()

        threading.Thread(target=cancel_soon).start()
        requests = [ask(text=f"Question {n}") for n in range(20)]
        outcomes = dict(world.llm.generate_many(requests, TEACHER, cancel=cancel))
        assert len(server.requests) <= 3
    assert sorted(outcomes) == list(range(20))
    assert {o.status for o in outcomes.values() if isinstance(o, GenerateResult)} == {"cancelled"}


def test_leaving_the_loop_early_stops_the_rest(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, max_parallel=2)
    requests = [ask(text=f"Question {n}") for n in range(50)]
    for _ in world.llm.generate_many(requests, TEACHER):
        break
    assert len(server.requests) < 10


def test_many_calls_keep_to_the_limit_and_one_refusal_stays_one(world: World) -> None:
    def slowly(_: Request) -> Reply:
        time.sleep(0.01)
        return openai_says("Hello")

    with StandIn(answer=slowly) as server:
        world.connect(server, OPEN, max_parallel=3)
        requests = [ask(text=f"Question {n}") for n in range(12)]
        requests[4] = ask(CLAUDE)
        outcomes = dict(world.llm.generate_many(requests, TEACHER))
        assert server.most_open <= 3
    assert [n for n, o in outcomes.items() if isinstance(o, CallRefusedError)] == [4]
    assert len(world.ledger) == 11


# --- kept answers --------------------------------------------------------------


def test_the_same_question_is_not_paid_twice(world: World, server: StandIn) -> None:
    connection = world.connect(server, OPEN)
    first = world.llm.generate(ask(), TEACHER)
    again = world.llm.generate(ask(), TEACHER)
    assert not first.from_cache
    assert again.from_cache
    assert again.text == first.text
    assert again.answered_at == first.answered_at
    assert (again.cost_micros, again.usage.attempts) == (0, 0)
    assert again.provenance == first.provenance
    assert len(server.requests) == len(world.ledger) == 1
    # It works without a connection to the service too, for example on a train.
    world.egress.take_back(world.egress.rules()[0].id)
    assert world.llm.generate(ask(), TEACHER).from_cache
    assert connection.id


@pytest.mark.parametrize(
    "changes",
    [
        {"sample": 1},
        {"temperature": 0.5},
        {"max_output_tokens": 5},
        {"seed": 1},
        {"stop": ("x",)},
        {"messages": (Message(role="user", content="Another"),)},
        {"use_cache": False},
    ],
)
def test_other_questions_are_asked(world: World, server: StandIn, changes: dict[str, Any]) -> None:
    world.connect(server, OPEN)
    world.llm.generate(ask(), TEACHER)
    assert not world.llm.generate(ask(**changes), TEACHER).from_cache


def test_a_kept_answer_passes_the_licence_gate_again(world: World) -> None:
    with StandIn(anthropic_says("Hello")) as server:
        world.connect(server, kind=ConnectionKind.ANTHROPIC)
        world.llm.generate(ask(CLAUDE), JUDGE)
        with pytest.raises(LicenceRefusedError):
            world.llm.generate(ask(CLAUDE), TEACHER)


def test_only_complete_answers_are_kept(world: World) -> None:
    with StandIn(openai_says("Hel", finish="length"), openai_says("Hello")) as server:
        world.connect(server, OPEN)
        assert world.llm.generate(ask(), TEACHER).status is ResultStatus.CUT
        assert world.llm.generate(ask(), TEACHER).text == "Hello"


def test_kept_answers_end(world: World, server: StandIn) -> None:
    world.connect(server, OPEN)
    world.llm.generate(ask(), TEACHER)
    assert world.answers.count() == 1
    world.time = world.now() + timedelta(days=31)
    assert not world.llm.generate(ask(), TEACHER).from_cache
    assert world.answers.count() == 1  # the old one made room
    assert world.answers.clear() == 1
    assert world.answers.count() == 0


def test_a_withdrawn_document_leaves_no_kept_answer(world: World) -> None:
    """Asked by #170: one that is on its way while everything is forgotten is not kept either."""

    meanwhile = [world.llm.forget_answers]

    def answer(_request: object) -> Reply:
        while meanwhile:
            assert meanwhile.pop()() == 0
        return openai_says("What the document said")

    with StandIn(answer=answer) as server:
        world.connect(server, OPEN)
        assert world.llm.generate(ask(), TEACHER).text == "What the document said"
        assert world.answers.count() == 0
        assert not world.llm.generate(ask(), TEACHER).from_cache
        assert world.llm.forget_answers() == 1
        assert not world.llm.generate(ask(), TEACHER).from_cache


# --- models on this computer ---------------------------------------------------


def test_a_local_model_starts_by_itself_and_costs_nothing(world: World, server: StandIn) -> None:
    world.serving.server = server
    set_budget(world, "0.01")
    result = world.llm.generate(ask(SMALL, context=CallContext(project_id="p1")), TEACHER)
    assert result.require_complete().cost_micros == 0
    assert world.serving.started == [ModelRef.base(SMALL)]
    (entry,) = world.ledger
    assert entry.path == THIS_COMPUTER
    revision = world.catalogue.get_model(SMALL).revision
    assert result.provenance.model_version == revision
    body = server.requests[0].body
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["max_tokens"] == 1024


def test_a_local_model_that_is_still_loading(world: World, server: StandIn) -> None:
    world.serving.server = server
    world.serving.states = [EndpointState.STARTING]
    with pytest.raises(ModelNotReadyError) as error:
        world.llm.generate(ask(SMALL), TEACHER)
    assert error.value.retry_after_seconds > 0
    assert world.serving.started  # it goes on loading
    world.serving.states = [EndpointState.STARTING, EndpointState.STARTING, EndpointState.READY]
    assert world.llm.generate(ask(SMALL, wait_for_model_seconds=9), TEACHER).text == "Hello there"
    world.serving.states = [EndpointState.STARTING, EndpointState.READY]
    outcomes = list(world.llm.generate_many([ask(SMALL, "Another")], TEACHER))
    assert isinstance(outcomes[0][1], GenerateResult)


def test_a_version_of_our_own_is_asked_by_its_id(
    world: World, server: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalogue shows it as a model, so a teacher or a judge needs no second ID (DST-11)."""
    base = world.catalogue.get_model(SMALL)
    new = sample_new_version()
    version = world.versions.register(
        replace(
            new,
            base=replace(new.base, model_id=SMALL, name=base.name),
            teachers=(TeacherRef(model_id=OPEN, name="A made-up name"),),
        )
    )
    monkeypatch.setattr(world.catalogue, "_versions", world.versions)
    world.connect(server, SMALL, OPEN)  # it has the base model, and not our version
    world.serving.server = server
    assert world.llm.find_route(version.id).place is Place.THIS_COMPUTER
    assert not world.serving.started
    result = world.llm.generate(ask(version.id), TEACHER)
    assert result.require_complete().text == "Hello there"
    assert world.serving.started == [ModelRef.version(version.id)]
    assert result.provenance.model_id == version.id
    assert world.ledger[-1].item == version.id
    assert world.llm.generate(ask(SMALL, version_id=version.id), TEACHER).text == "Hello there"
    assert set(world.serving.started) == {ModelRef.version(version.id)}
    with pytest.raises(RequestNotValidError, match="was not built on"):
        world.llm.generate(ask(OPEN, version_id=version.id), TEACHER)


def test_a_server_that_runs_already_answers(world: World, server: StandIn) -> None:
    """The test chat starts its own servers, and stops them when it closes (#137)."""
    world.connect(server, SMALL)  # it offers the same model, and is not used
    world.serving.server = server
    chat = world.serving.start(ModelRef.base(SMALL), serving.Purpose.TEST_CHAT)
    world.serving.started.clear()
    result = world.llm.generate(ask(SMALL, endpoint_id=chat.id), TEACHER)
    assert result.require_complete().text == "Hello there"
    assert server.requests[-1].body["model"] == chat.model_name
    assert world.serving.started == []
    (entry,) = world.ledger
    assert entry.path == THIS_COMPUTER
    with pytest.raises(RequestNotValidError, match="does not run"):
        world.llm.generate(ask(OPEN, endpoint_id=chat.id), TEACHER)
    with pytest.raises(ModelNotAvailableError):
        world.llm.generate(ask(SMALL, "Another", endpoint_id="gone"), TEACHER)
    with pytest.raises(LicenceRefusedError):
        world.llm.generate(ask(CLAUDE, endpoint_id=chat.id), TEACHER)


def test_a_cancel_while_the_model_loads(world: World) -> None:
    world.serving.states = [EndpointState.STARTING]
    cancel = CancelToken()
    threading.Timer(0.1, cancel.cancel).start()
    request = ask(SMALL, wait_for_model_seconds=60)
    assert world.llm.generate(request, TEACHER, cancel=cancel).status is ResultStatus.CANCELLED


def test_a_local_model_that_does_not_start(world: World) -> None:
    world.serving.states = [EndpointState.FAILED]
    with pytest.raises(ModelNotAvailableError) as error:
        world.llm.generate(ask(SMALL), TEACHER)
    assert "too little memory" in error.value.detail


def test_the_route_of_a_model(world: World, server: StandIn) -> None:
    here = world.llm.find_route(SMALL)
    assert (here.place, here.stays_here) == (Place.THIS_COMPUTER, True)
    assert here.price_path == THIS_COMPUTER
    nowhere = world.llm.find_route(CLAUDE)
    assert nowhere.place is Place.NOWHERE
    assert "Connections" in nowhere.next_step

    world.connect(server, SMALL)
    same_computer = world.llm.find_route(SMALL)
    assert (same_computer.place, same_computer.stays_here) == (Place.CONNECTION, True)
    world.connect(
        server, CLAUDE, base_url="https://models.example.com/v1", internal=False, name="Elsewhere"
    )
    away = world.llm.find_route(CLAUDE)
    assert (away.place, away.stays_here) == (Place.CONNECTION, False)
    assert "Elsewhere" in away.detail
    assert world.serving.started == []
    assert server.requests == []


def test_a_route_to_an_address_that_nobody_allowed(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, allow_address=False)
    route = world.llm.find_route(OPEN)
    assert route.place is Place.NOWHERE
    assert route.next_step


def test_a_connection_of_the_user_comes_before_the_own_computer(
    world: World, server: StandIn
) -> None:
    world.connect(server, SMALL)
    world.llm.generate(ask(SMALL), TEACHER).require_complete()
    assert world.serving.started == []
    assert server.requests[0].body["model"] == f"sample/{SMALL}"


def test_texts_that_have_to_stay_here_never_go_to_a_connection(
    world: World, server: StandIn
) -> None:
    models = (SMALL, CLAUDE, DEFAULT_EMBEDDING_ID)
    away = "https://models.example.com/v1"
    world.connect(server, *models, base_url=away, internal=False)
    world.serving.server = server
    result = world.llm.generate(ask(SMALL, local_only=True), JUDGE)
    assert result.status is ResultStatus.COMPLETE
    assert world.serving.started == [ModelRef.base(SMALL)]
    with StandIn(answer=lambda _: Reply(body={"data": [{"index": 0, "embedding": [1.0]}]})) as here:
        world.serving.server = here
        world.llm.embed(["one"], local_only=True)
        assert len(here.requests) == 1

    asked = len(server.requests)
    (outcome,) = world.llm.generate_many([ask(CLAUDE, local_only=True)], JUDGE)
    assert isinstance(outcome[1], LocalOnlyError)
    assert len(server.requests) == asked


def test_a_model_server_that_the_user_runs_here_may_have_the_texts(
    world: World, server: StandIn
) -> None:
    world.connect(server, SMALL)
    world.llm.generate(ask(SMALL, local_only=True), TEACHER).require_complete()
    assert world.serving.started == []


def test_vllm_counts_with_the_messages(world: World) -> None:
    def answer(request: Request) -> Reply:
        if request.path == "/tokenize":
            assert request.body["messages"]
            return Reply(body={"count": 100, "max_model_len": 4096})
        return openai_says("Hello")

    with StandIn(answer=answer) as server:
        world.serving.server = server
        world.serving.engine = Engine.VLLM
        result = world.llm.generate(ask(SMALL, "word " * 2900), TEACHER)
        assert result.status is ResultStatus.COMPLETE


# --- vectors -------------------------------------------------------------------


def test_vectors_come_in_batches_and_in_order(world: World) -> None:
    def answer(request: Request) -> Reply:
        texts = request.body["input"]
        assert len(texts) <= 64
        rows = [{"index": i, "embedding": [float(text)]} for i, text in enumerate(texts)]
        return Reply(body={"data": rows[::-1], "usage": {"prompt_tokens": len(texts)}})

    with StandIn(answer=answer) as server:
        world.serving.server = server
        result = world.llm.embed([str(n) for n in range(150)])
        assert len(server.requests) == 3
    assert [vector[0] for vector in result.vectors] == list(range(150))
    assert result.usage.input_tokens == 150
    assert not result.usage.estimated
    assert len(world.ledger) == 3
    assert result.cost_micros == 0
    assert [entry.action for entry in world.calls] == ["llm.call_started", "llm.call_ended"]


def test_vectors_that_do_not_come(world: World) -> None:
    with StandIn(refuses(500)) as server:
        world.serving.server = server
        with pytest.raises(LlmCallFailedError) as error:
            world.llm.embed(["one"])
    assert error.value.result.status is ResultStatus.ERROR
    assert error.value.next_step
    with pytest.raises(TextTooLongError):
        world.llm.embed(["word " * 100_000])


# --- the log -------------------------------------------------------------------


def test_the_log_has_the_model_the_size_and_the_time_but_never_the_text(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    replies = [
        openai_says(SECRET_ANSWER, reasoning=SECRET_ANSWER),
        refuses(500),
        refuses(400),
        openai_says(json.dumps({"label": SECRET_ANSWER})),
    ]
    with StandIn(*replies) as server:
        world.connect(server, OPEN)
        assert world.llm.generate(ask(), TEACHER).text == SECRET_ANSWER
        failed = world.llm.generate(ask(text=SECRET_PROMPT * 2), TEACHER)
        assert failed.status is ResultStatus.ERROR
        invalid = world.llm.generate(ask(response_schema=SCHEMA), TEACHER)
        assert invalid.status is ResultStatus.INVALID
    lines = [record.getMessage() for record in caplog.records]
    lines += [record.exc_text or "" for record in caplog.records]
    ours = [line for line in lines if line.startswith("model call")]
    assert len(ours) == 3
    assert OPEN in ours[0]
    assert "11 + 7 tokens" in ours[0]
    assert "ms" in ours[0]
    said = "\n".join(lines) + repr(world.audit.entries) + repr(world.ledger)
    assert "SECRET" not in said
    assert "sample-key" not in said
