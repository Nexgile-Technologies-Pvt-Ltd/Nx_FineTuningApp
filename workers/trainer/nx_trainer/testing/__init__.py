"""Made-up rows, a small tokenizer and a run folder, for the tests of both workers.

They prove only that the code works, and say nothing about the quality of any real model.
"""

# The training libraries live only in the environment of a worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import (
    REWARDS_FOLDER,
    BaseModelRef,
    DatasetRef,
    Event,
    Grade,
    GradeProblem,
    GradeReply,
    GradeRequest,
    GraderRef,
    Method,
    Reinforcement,
    RowsFile,
    RunFolder,
    RunInputs,
    RunSpec,
    Settings,
    SimulatedTool,
    Stage,
    StageInputs,
    Target,
    TargetKind,
    Teacher,
    ToolAnswer,
    ToolSet,
    ToolsFile,
    ToolsRef,
    Validation,
    dump_run_file,
    file_digest,
    write_atomic,
)

BASE = BaseModelRef(id="sample/mini", commit="0" * 40)

COLOURS = ["red", "blue", "green", "white", "black", "yellow", "brown", "grey"]

TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)


def chat(question: str, answer: str, row_id: str = "r") -> dict[str, Any]:
    return {
        "row_id": row_id,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ],
    }


def sample_rows(count: int = 16) -> list[dict[str, Any]]:
    """Which colour belongs to which made-up form. The answer needs the question."""
    return [
        chat(f"Sample form {i}: which colour?", f"The colour is {COLOURS[i % 8]}.", f"row-{i}")
        for i in range(count)
    ]


def sample_pairs(count: int = 16) -> list[dict[str, Any]]:
    """The same made-up forms. The better answer names the colour, and the worse one another."""
    return [
        {
            "row_id": f"pair-{i}",
            "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
            "chosen": [{"role": "assistant", "content": f"The colour is {COLOURS[i % 8]}."}],
            "rejected": [
                {"role": "assistant", "content": f"The colour is {COLOURS[(i + 3) % 8]}."}
            ],
        }
        for i in range(count)
    ]


def sample_ratings(count: int = 16, bad: int | None = None) -> list[dict[str, Any]]:
    """The same made-up forms, each with one answer that is good or bad. The last `bad` ones are
    bad. Without it, every second one is."""
    out = []
    for i in range(count):
        good = i % 2 == 0 if bad is None else i < count - bad
        colour = COLOURS[(i if good else i + 3) % 8]
        out.append(
            {
                "row_id": f"rated-{i}",
                "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
                "answer": [{"role": "assistant", "content": f"The colour is {colour}."}],
                "good": good,
            }
        )
    return out


def sample_questions(count: int = 16) -> list[dict[str, Any]]:
    """The same made-up forms as rows of reinforcement tuning, as the engine writes them."""
    return [
        {
            "row_id": f"question-{i}",
            "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
            "reference": f"The colour is {COLOURS[i % 8]}.",
        }
        for i in range(count)
    ]


# Tool-using agents. Two made-up tools of a made-up insurer.

HOLDERS = ["Ana", "Ben", "Cleo", "Dev", "Eli", "Fay", "Gus", "Hal", "Ivy", "Jon", "Kim", "Lou"]
TRAINED_POLICIES = 8
"""The first policies have answers in training. The others are kept for the test."""


def sample_tools(policies: int = len(HOLDERS)) -> ToolSet:
    """`find_policy` names the holder of a policy, and `count_claims` counts its claims of a
    year. The answers of the last policies are given only in the test."""
    return ToolSet(
        tools=(
            SimulatedTool(
                name="find_policy",
                description="Finds a made-up policy and names its holder.",
                parameters={
                    "type": "object",
                    "properties": {"policy_id": {"type": "string", "description": "Like P-1."}},
                    "required": ["policy_id"],
                },
                answers=tuple(
                    ToolAnswer(
                        when={"policy_id": f"P-{i + 1}"},
                        result={"holder": HOLDERS[i]},
                        test_only=i >= TRAINED_POLICIES,
                        made_up=False,
                    )
                    for i in range(policies)
                ),
            ),
            SimulatedTool(
                name="count_claims",
                description="Counts the claims of a made-up policy in one year.",
                parameters={
                    "type": "object",
                    "properties": {
                        "policy_id": {"type": "string"},
                        "year": {"type": "integer"},
                    },
                    "required": ["policy_id", "year"],
                },
                otherwise=ToolAnswer(result={"claims": 0}),
            ),
        )
    )


def agent_talk(i: int) -> list[dict[str, Any]]:
    """A recorded conversation: the question, the call, the tool's answer, and the answer."""
    policy = f"P-{i + 1}"
    return [
        {"role": "user", "content": f"Who holds policy {policy}?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"call-{i}",
                    "type": "function",
                    "function": {
                        "name": "find_policy",
                        "arguments": json.dumps({"policy_id": policy}),
                    },
                }
            ],
        },
        {
            "role": "tool",
            "name": "find_policy",
            "tool_call_id": f"call-{i}",
            "content": json.dumps({"holder": HOLDERS[i % len(HOLDERS)]}),
        },
        {"role": "assistant", "content": f"{HOLDERS[i % len(HOLDERS)]} holds policy {policy}."},
    ]


def sample_agent_rows(numbers: Sequence[int]) -> list[dict[str, Any]]:
    """Recorded conversations as rows of supervised tuning, with the tools of the row."""
    tools = [tool.for_template() for tool in sample_tools().tools]
    return [{"row_id": f"talk-{i}", "messages": agent_talk(i), "tools": tools} for i in numbers]


def sample_agent_questions(numbers: Sequence[int]) -> list[dict[str, Any]]:
    """The same conversations as rows of reinforcement tuning, as the engine writes them."""
    return [
        {
            "row_id": f"ask-{i}",
            "prompt": agent_talk(i)[:-1],
            "reference": agent_talk(i)[-1]["content"],
        }
        for i in numbers
    ]


def agent_texts() -> list[str]:
    """For a tokenizer that knows the words of the tool calls."""
    texts = []
    for i in range(len(HOLDERS)):
        for message in agent_talk(i):
            texts.append(str(message["content"]))
            texts.extend(
                json.dumps({"name": c["function"]["name"], "arguments": c["function"]["arguments"]})
                for c in message.get("tool_calls", [])
            )
    return [*texts, "<tool_call>", "</tool_call>", "<tool_response>", "</tool_response>"]


SAMPLE_GRADER = GraderRef(test_set_id="sample-graders", test_set_version=1, test_id="sample-test")

type Decide = Callable[[GradeRequest], Sequence[Grade] | GradeProblem]


@contextmanager
def grading_desk(folder: RunFolder, decide: Decide) -> Iterator[list[GradeRequest]]:
    """Does what the engine's desk does, with `decide` in place of the graders of the app. Gives
    the requests that it answered."""
    asked: list[GradeRequest] = []
    stop = threading.Event()

    def answer() -> None:
        place = folder.path / REWARDS_FOLDER
        while not stop.wait(0.01):
            for path in sorted(place.glob("ask-*.json")):
                reply = path.with_name(path.name.replace("ask-", "reply-"))
                if reply.exists():
                    continue
                try:
                    request = GradeRequest.model_validate_json(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue  # taken back meanwhile
                asked.append(request)
                decided = decide(request)
                done = (
                    GradeReply(number=request.number, problem=decided)
                    if isinstance(decided, GradeProblem)
                    else GradeReply(number=request.number, grades=tuple(decided))
                )
                part = reply.with_name(f".{reply.name}.part")
                part.write_text(done.model_dump_json(by_alias=True), encoding="utf-8")
                part.replace(reply)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        yield asked
    finally:
        stop.set()
        thread.join()


def sample_plain(count: int = 16) -> list[dict[str, Any]]:
    """Made-up plain text without a question."""
    return [
        {"row_id": f"text-{i}", "text": f"Sample form {i} is {COLOURS[i % 8]}. Nobody uses it."}
        for i in range(count)
    ]


def sample_texts() -> list[str]:
    return [message["content"] for row in sample_rows(64) for message in row["messages"]]


TOOL_TEMPLATE = (
    "{%- if tools %}<|im_start|>system\n"
    "{% for tool in tools %}{{ tool.function.name }}: {{ tool.function.description }}\n{% endfor %}"
    "<|im_end|>\n"
    "{%- endif %}"
    "{%- for message in messages %}"
    "{%- if message.role == 'assistant' %}<|im_start|>assistant\n"
    "{% for call in message.tool_calls or [] %}<tool_call>"
    "{{ {'name': call.function.name, 'arguments': call.function.arguments} | tojson }}"
    "</tool_call>{% endfor %}"
    "{{ message.content or '' }}<|im_end|>\n"
    "{%- else %}<|im_start|>{{ message.role }}\n{{ message.content }}<|im_end|>\n"
    "{%- endif %}"
    "{%- endfor %}"
    "{%- if add_generation_prompt %}<|im_start|>assistant\n{% endif %}"
)
"""A made-up chat template with tools, short enough for a tiny model. It writes tool calls as
Qwen 3 does, so that TRL's `qwen3_template` reads them back."""


def of[T](kind: type[T], events: Sequence[Event]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]


def make_tokenizer(texts: Sequence[str], vocabulary: int = 400, template: str = TEMPLATE) -> Any:
    """Learns its words from `texts`, and has a chat template."""
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import PreTrainedTokenizerFast

    tokenizer = Tokenizer(models.BPE())
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tokenizer.decoder = decoders.ByteLevel()
    tokenizer.train_from_iterator(
        texts,
        trainers.BpeTrainer(
            vocab_size=vocabulary,
            special_tokens=["<|endoftext|>", "<|im_start|>", "<|im_end|>"],
            initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
            show_progress=False,
        ),
    )
    return PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        eos_token="<|im_end|>",
        pad_token="<|endoftext|>",
        chat_template=template,
    )


def _stage(number: int, method: Method, chosen: dict[str, Any], teacher: Teacher | None) -> Stage:
    """`chosen` are the settings. For reinforcement tuning they can hold `reinforcement` too, and
    `tools` with the tool set and `max_turns`."""
    chosen = dict(chosen)
    graders: dict[str, Any] = {}
    if method is Method.GRPO:
        graders = {
            "grader": SAMPLE_GRADER,
            "reinforcement": Reinforcement(**chosen.pop("reinforcement", {})),
        }
        if (tools := chosen.pop("tools", None)) is not None:
            graders["tools"] = ToolsRef(
                tool_set_id="sample-tools",
                digest=tools["set"].digest,
                max_turns=tools.get("max_turns", 6),
            )
    return Stage(
        method=method,
        dataset=DatasetRef(version_id=f"sample-{number}", digest="0" * 64),
        settings=Settings(**chosen),
        teacher=teacher if method is Method.DISTIL_ON_POLICY else None,
        **graders,
    )


def _write_tools(folder: RunFolder, number: int, tool_set: ToolSet) -> ToolsFile:
    path = folder.data / f"stage-{number}" / "tools.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tool_set.text(), encoding="utf-8", newline="\n")
    return ToolsFile(
        path=f"data/stage-{number}/tools.json",
        sha256=file_digest(path),
        tools=len(tool_set.tools),
        answers=tool_set.answer_count,
    )


def _write(folder: RunFolder, name: str, rows: Sequence[dict[str, Any]]) -> RowsFile:
    path = folder.data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as file:
        file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return RowsFile(path=f"data/{name}", sha256=file_digest(path), rows=len(rows))


def make_run_folder(
    place: Path,
    rows: Sequence[dict[str, Any]] | None = None,
    validation: Sequence[dict[str, Any]] | None = None,
    *,
    name: str = "run 1 ä",
    settings: dict[str, Any] | None = None,
    checks: dict[str, Any] | None = None,
    stages: Sequence[tuple[Method, Any, Any, dict[str, Any]]] | None = None,
    inputs: dict[str, Any] | None = None,
    teacher: Teacher | None = None,
    **spec: Any,
) -> RunFolder:
    """Prepares a run folder as the engine does. Each stage is (method, rows, validation rows,
    settings). `checks` is the part `validation` of the run file. `teacher` is for the stages of
    on-policy distillation. A test puts the files of its adapter into the folder `teacher`."""
    folder = RunFolder(place / name)
    rows = sample_rows() if rows is None else rows
    validation = rows if validation is None else validation
    plan = stages or [(Method.SFT, rows, validation, settings or {})]
    defaults: dict[str, Any] = {
        "epochs": 3,
        "learning_rate": 0.01,
        "batch_size": 4,
        "gradient_accumulation": 1,
        "max_length": 64,
    }
    made = RunSpec(
        **{
            "name": "Sample",
            "base_model": BASE,
            "target": Target(kind=TargetKind.LOCAL_CPU),
            "validation": Validation(**(checks or {})),
            "stages": tuple(
                _stage(i, method, defaults | chosen, teacher)
                for i, (method, _, _, chosen) in enumerate(plan)
            ),
        }
        | spec
    )
    files = tuple(
        StageInputs(
            train=_write(folder, f"stage-{i}/train.jsonl", train),
            validation=_write(folder, f"stage-{i}/validation.jsonl", check) if check else None,
            tools=_write_tools(folder, i, chosen["tools"]["set"]) if "tools" in chosen else None,
            teacher_adapter="teacher" if stage.teacher and stage.teacher.adapter else None,
        )
        for i, ((_, train, check, chosen), stage) in enumerate(zip(plan, made.stages, strict=True))
    )
    write_atomic(folder.run_file, dump_run_file(made))
    prepared = RunInputs(
        **{
            "run_id": folder.path.name,
            "run_file_digest": made.digest,
            "stages": files,
            "code_version": "test",
            "sample": True,
        }
        | (inputs or {})
    )
    write_atomic(folder.inputs, prepared.model_dump_json(by_alias=True))
    return folder
