"""Tool-using agents (TRN-14) with two made-up tools. The tiny model proves that the path works,
and its scores say nothing about the quality of any model."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nx_engine.contracts.training import (
    NO_ANSWER,
    Adapter,
    AdapterType,
    Grade,
    GradePurpose,
    GraderCheckEvent,
    GradeRequest,
    Method,
    Reinforcement,
    RewardEvent,
    RewardSample,
    RunFolder,
    ToolAnswerKind,
    WarningEvent,
)
from nx_trainer.agents import (
    NETWORK_REFUSED,
    SimulatedCall,
    Simulator,
    no_network,
    sample_messages,
    talk_of,
)
from nx_trainer.failures import WorkerFailure
from nx_trainer.reinforcement import GraderDesk, Rewards
from nx_trainer.rows import QuestionRow
from nx_trainer.testing import (
    TEMPLATE,
    grading_desk,
    make_tokenizer,
    of,
    sample_agent_questions,
    sample_agent_rows,
    sample_texts,
    sample_tools,
)

MakeRun = Callable[..., RunFolder]
Train = Callable[..., tuple[int, list[Any]]]


def call(name: str, **values: Any) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "arguments": values}}


# The simulator


def test_the_simulator_answers_recorded_and_made_up_values() -> None:
    simulator = Simulator(sample_tools(), test=False)
    text, kind = simulator.answer("find_policy", {"policy_id": "P-1"})
    assert (json.loads(text), kind) == ({"holder": "Ana"}, ToolAnswerKind.RECORDED)
    # `count_claims` has no recorded answers, and a made-up one for every value.
    text, kind = simulator.answer("count_claims", {"policy_id": "P-1", "year": 2025})
    assert (json.loads(text), kind) == ({"claims": 0}, ToolAnswerKind.MADE_UP)


@pytest.mark.parametrize(
    ("name", "values", "said"),
    [
        ("send_money", {"to": "Ana"}, "There is no tool 'send_money'. The tools are: "),
        ("find_policy", {}, "find_policy needs the value 'policy_id'."),
        ("find_policy", {"policy_id": "P-1", "x": 1}, "find_policy takes no value 'x'."),
        ("find_policy", {"policy_id": 1}, "must be of the type string"),
        ("count_claims", {"policy_id": "P-1", "year": "2025"}, "must be of the type integer"),
        ("count_claims", {"policy_id": "P-1", "year": True}, "must be of the type integer"),
        ("find_policy", "P-1", "must be an object"),
        ("find_policy", {"policy_id": "P-99"}, NO_ANSWER),
    ],
)
def test_a_tool_that_does_not_exist_or_wrong_values_get_an_error(
    name: str, values: Any, said: str
) -> None:
    text, kind = Simulator(sample_tools(), test=True).answer(name, values)
    assert kind is ToolAnswerKind.ERROR
    assert said in json.loads(text)["error"]


def test_a_value_out_of_its_choices_gets_an_error() -> None:
    tools = sample_tools().model_dump(by_alias=True)
    tools["tools"][0]["parameters"]["properties"]["policy_id"]["enum"] = ["P-1"]
    simulator = Simulator(type(sample_tools()).model_validate(tools), test=True)
    text, kind = simulator.answer("find_policy", {"policy_id": "P-2"})
    assert kind is ToolAnswerKind.ERROR
    assert json.loads(text) == {
        "error": "The value 'policy_id' of find_policy must be one of: \"P-1\"."
    }


def test_answers_for_the_test_are_never_given_in_training() -> None:
    training, test = Simulator(sample_tools(), test=False), Simulator(sample_tools(), test=True)
    assert training.answer("find_policy", {"policy_id": "P-9"})[1] is ToolAnswerKind.ERROR
    text, kind = test.answer("find_policy", {"policy_id": "P-9"})
    assert (json.loads(text), kind) == ({"holder": "Ivy"}, ToolAnswerKind.TEST_ONLY)
    test.answer("find_policy", {"policy_id": "P-1"})
    assert test.unseen == 1
    # Looking up changes nothing.
    test.look_up("find_policy", {"policy_id": "P-10"})
    assert test.unseen == 1


def test_a_tool_is_a_schema_for_the_template_and_a_function_for_the_loop() -> None:
    simulator = Simulator(sample_tools(), test=False)
    found = simulator.tools()[0]
    assert isinstance(found, SimulatedCall) and isinstance(found, dict)
    assert found["function"]["name"] == found.__name__ == "find_policy"
    assert json.loads(found(policy_id="P-2")) == {"holder": "Ben"}
    assert found in simulator.tools()[:1] or found not in simulator.tools()


def test_no_run_can_reach_a_network_address() -> None:
    connect = socket.socket.connect
    with no_network():
        with pytest.raises(ConnectionRefusedError, match="cannot reach a network address"):
            socket.create_connection(("example.com", 80), timeout=1)
        with pytest.raises(ConnectionRefusedError):
            socket.getaddrinfo("example.com", 443)
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as one,
            pytest.raises(ConnectionRefusedError),
        ):
            one.connect(("127.0.0.1", 9))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as one, pytest.raises(OSError):
            one.sendto(b"x", ("127.0.0.1", 9))
        # The parts of one process can still talk to each other.
        left, right = socket.socketpair()
        with left, right:
            left.sendall(b"ok")
            assert right.recv(2) == b"ok"
    assert socket.socket.connect is connect
    assert NETWORK_REFUSED.endswith("(TRN-14).")


# What the model said


def test_a_conversation_counts_its_calls_errors_and_whether_it_ended() -> None:
    simulator = Simulator(sample_tools(), test=False)
    said: list[dict[str, Any]] = [
        {"role": "assistant", "content": "", "tool_calls": [call("find_policy", policy_id="P-1")]},
        {"role": "tool", "name": "find_policy", "content": '{"holder": "Ana"}'},
        {"role": "assistant", "content": "", "tool_calls": [call("send_money", to="Ana")]},
        {
            "role": "tool",
            "name": "send_money",
            "content": "{'error': 'Tool send_money not found.'}",
        },
        {"role": "assistant", "content": "Ana holds it."},
    ]
    talk = talk_of(said, simulator)
    assert (talk.calls, talk.refused, talk.unfinished, talk.last) == (2, 1, False, "Ana holds it.")
    endless = talk_of(said[:3], simulator)
    assert endless.unfinished


def test_a_conversation_shows_each_call_and_where_its_answer_came_from() -> None:
    simulator = Simulator(sample_tools(), test=True)
    prompt = [{"role": "user", "content": "Who holds policy P-9?"}]
    said: list[dict[str, Any]] = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                call("find_policy", policy_id="P-9"),
                call("count_claims", policy_id="P-9", year=2025),
            ],
        },
        {"role": "tool", "name": "find_policy", "content": '{"holder": "Ivy"}'},
        {"role": "tool", "name": "count_claims", "content": '{"claims": 0}'},
        {"role": "assistant", "content": "Ivy holds it."},
    ]
    shown = sample_messages(prompt, talk_of(said, simulator), simulator, 100)
    assert [one.role for one in shown] == ["user", "assistant", "tool", "tool", "assistant"]
    assert [(one.name, one.arguments) for one in shown[1].tool_calls] == [
        ("find_policy", '{"policy_id": "P-9"}'),
        ("count_claims", '{"policy_id": "P-9", "year": 2025}'),
    ]
    assert [one.simulated for one in shown[2:4]] == [
        ToolAnswerKind.TEST_ONLY,
        ToolAnswerKind.MADE_UP,
    ]
    assert shown[0].simulated is None and shown[4].content == "Ivy holds it."


class Notes:
    """Stands in for the session: the run folder and the events."""

    def __init__(self, folder: RunFolder) -> None:
        self.folder = folder
        self.events: list[tuple[type, dict[str, Any]]] = []

    def event(self, kind: type, **fields: Any) -> None:
        self.events.append((kind, fields))


def agent_row(number: int) -> QuestionRow:
    row = sample_agent_questions([number])[0]
    question = row["prompt"][0]
    return QuestionRow(row["row_id"], [1], "", question["content"], row["reference"], (question,))


def test_an_unfinished_conversation_earns_nothing_and_costs_nothing(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    notes = Notes(folder)
    tools = sample_tools()
    rewards = Rewards(
        notes,  # type: ignore[arg-type]
        0,
        Reinforcement(answers_per_question=2, max_answer_tokens=64),
        GraderDesk(notes, 0, lambda: False),  # type: ignore[arg-type]
        [agent_row(0)],
        (Simulator(tools, test=False), Simulator(tools, test=True)),
        2,
    )
    rewards.end_tokens = {0}
    finished: list[dict[str, Any]] = [
        {"role": "assistant", "content": "", "tool_calls": [call("find_policy", policy_id="P-1")]},
        {"role": "tool", "name": "find_policy", "content": '{"holder": "Ana"}'},
        {"role": "assistant", "content": "Ana holds policy P-1."},
    ]
    again: dict[str, Any] = {
        "role": "assistant",
        "content": "",
        "tool_calls": [call("find_policy", policy_id="P-2")],
    }
    endless = [*finished[:2], again]

    def decide(request: GradeRequest) -> list[Grade]:
        return [Grade(passed=True, reason="sample") for _ in request.answers]

    with grading_desk(folder, decide) as asked:
        got = rewards(
            prompts=[[], []],
            completions=[finished, endless],
            completion_ids=[[5, 0], [5, 0]],
            trainer_state=SimpleNamespace(global_step=0),
            question=[0, 0],
        )
    assert got == [1.0, 0.0]
    # Only the conversation that ended went to the graders, with its last answer.
    assert [one.answer for one in asked[0].answers] == ["Ana holds policy P-1."]
    rewards.step_event(1)
    fields = notes.events[-1][1]
    assert (fields["tool_calls"], fields["tool_errors"], fields["unfinished"]) == (1.5, 0.0, 0.5)
    samples = [
        RewardSample.model_validate_json(line)
        for line in folder.samples.read_text(encoding="utf-8").splitlines()
    ]
    assert [one.unfinished for one in samples] == [False, True]
    assert "after 2 turns" in samples[1].reason
    assert [one.role for one in samples[0].conversation] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]


# The loop of the test, with a model that always calls a tool


class Caller:
    """Stands in for a model that answers every time with the same tokens."""

    training = True

    def __init__(self, answer: list[int]) -> None:
        self.answer = answer
        self.prompts = 0

    def parameters(self) -> Any:
        import torch

        yield torch.zeros(1)

    def eval(self) -> None:
        self.training = False

    def train(self, mode: bool = True) -> None:
        self.training = mode

    def generate(self, input_ids: Any, **_: Any) -> Any:
        import torch

        self.prompts += 1
        return torch.cat([input_ids, torch.tensor([self.answer])], dim=1)


def stand_in(tokenizer: Any, model: Caller) -> Any:
    return SimpleNamespace(
        model=model,
        processing_class=tokenizer,
        _tokenizer=tokenizer,
        eos_token_ids=[tokenizer.eos_token_id],
        chat_template=None,
    )


@pytest.fixture
def tool_tokenizer() -> Any:
    pytest.importorskip("torch", reason="needs the environment of the worker")
    from nx_trainer.testing import agent_texts
    from trl.chat_template_utils import add_response_schema, qwen2_5_chat_template

    tokenizer = make_tokenizer([*sample_texts(), *agent_texts()], 600, qwen2_5_chat_template)
    return add_response_schema(tokenizer)


def calls(tokenizer: Any, name: str, **values: Any) -> list[int]:
    text = json.dumps({"name": name, "arguments": values})
    return list(tokenizer(f"<tool_call>\n{text}\n</tool_call><|im_end|>")["input_ids"])


def test_a_conversation_that_does_not_end_stops_at_the_limit_of_turns(
    tool_tokenizer: Any,
) -> None:
    from nx_trainer.trainers import WatchedGRPOTrainer

    model = Caller(calls(tool_tokenizer, "find_policy", policy_id="P-9"))
    simulator = Simulator(sample_tools(), test=True)
    [(said, written)] = WatchedGRPOTrainer.converse(
        stand_in(tool_tokenizer, model), [agent_row(8)], simulator, 3, 10_000
    )
    # Three rounds of calls were answered, and the calls of the fourth answer were not.
    assert model.prompts == 4
    assert [one["role"] for one in said] == ["assistant", "tool"] * 3 + ["assistant"]
    assert json.loads(said[1]["content"]) == {"holder": "Ivy"}
    assert simulator.unseen == 3
    assert talk_of(said, simulator).unfinished
    assert len(written) == 4 * len(model.answer)


def test_a_call_of_a_tool_that_does_not_exist_gets_an_error_in_the_test(
    tool_tokenizer: Any,
) -> None:
    from nx_trainer.trainers import WatchedGRPOTrainer

    model = Caller(calls(tool_tokenizer, "send_money", to="Ana"))
    [(said, _)] = WatchedGRPOTrainer.converse(
        stand_in(tool_tokenizer, model),
        [agent_row(0)],
        Simulator(sample_tools(), test=True),
        1,
        999,
    )
    assert "There is no tool 'send_money'" in json.loads(said[1]["content"])["error"]


def test_a_model_whose_template_cannot_call_tools_is_refused_before_it_loads() -> None:
    pytest.importorskip("torch", reason="needs the environment of the worker")
    from nx_trainer.torch_backend import check_tool_calls

    with pytest.raises(WorkerFailure) as refused:
        check_tool_calls(make_tokenizer(sample_texts(), 400, TEMPLATE), "sample/mini")
    assert refused.value.code == "model_cannot_call_tools"


# The whole path


def test_an_agent_learns_with_simulated_tools_and_is_tested_on_answers_it_never_saw(
    make_run: MakeRun, train: Train, agent_mini: Path
) -> None:
    pytest.importorskip("torch", reason="needs the environment of the worker")
    trained, tested = range(8), range(8, 12)
    settings = {
        "epochs": 1,
        "learning_rate": 0.01,
        "batch_size": 4,
        "gradient_accumulation": 1,
        "max_length": 512,
        "reinforcement": {"answers_per_question": 4, "max_answer_tokens": 96, "check_questions": 4},
        "tools": {"set": sample_tools(), "max_turns": 2},
    }
    first = {"epochs": 20, "learning_rate": 0.01, "batch_size": 4, "max_length": 256}
    folder = make_run(
        stages=[
            # The tiny model learns the calls of every policy by heart first, so that it calls
            # the tools at all. Then the answers of the last policies come only in the test.
            (Method.SFT, sample_agent_rows(range(12)), sample_agent_rows(trained)[:4], first),
            (
                Method.GRPO,
                sample_agent_questions(trained),
                sample_agent_questions(tested),
                settings,
            ),
        ],
        checks={"every_steps": 2},
        adapter=Adapter(type=AdapterType.NONE),
    )

    def holder_named(request: GradeRequest) -> list[Grade]:
        return [
            Grade(passed=one.reference.split()[0] in one.answer, reason="holder")
            for one in request.answers
        ]

    with grading_desk(folder, holder_named) as asked:
        code, events = train(folder, agent_mini)
    assert code == 0, events[-3:]
    warned = {event.code for event in of(WarningEvent, events)}
    assert "tools_simulated" in warned and "no_unseen_tool_answers" not in warned
    rewards = of(RewardEvent, events)
    assert rewards and all(one.tool_calls is not None for one in rewards)
    assert all(one.unfinished is not None for one in rewards)
    checks = of(GraderCheckEvent, events)
    assert checks and all(one.unseen_tool_answers is not None for one in checks)
    assert {one.purpose for one in asked} == {GradePurpose.TRAIN, GradePurpose.CHECK}
    samples = [
        RewardSample.model_validate_json(line)
        for line in folder.samples.read_text(encoding="utf-8").splitlines()
    ]
    assert {one.purpose for one in samples} == {GradePurpose.TRAIN, GradePurpose.CHECK}
    # Every sample is a whole conversation that begins with the question.
    assert all(one.conversation and one.conversation[0].role == "user" for one in samples)
    # TRL's tool loop called the simulated tools, and the conversations show each call.
    assert rewards[0].tool_calls
    shown = [message for one in samples for message in one.conversation]
    assert any(message.tool_calls for message in shown)
    assert any(message.role == "tool" and message.simulated for message in shown)
