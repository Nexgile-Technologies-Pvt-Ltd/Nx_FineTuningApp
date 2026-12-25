"""Tool-using agents (TRN-14): the model calls tools over several turns, and a simulator answers
from `nx.tools/v1`. Nothing here reaches a real tool: the simulator only looks up answers, and
`no_network` makes every connection to an address fail while an agent trains.

docs/decisions/E14.12.md says which parts of TRL 1.20.0 this relies on.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import (
    NO_ANSWER,
    SampleCall,
    SampleMessage,
    SimulatedTool,
    ToolAnswer,
    ToolAnswerKind,
    ToolSet,
    ToolsFile,
    file_digest,
)

from nx_trainer.failures import WorkerFailure

NETWORK_REFUSED = "A training run cannot reach a network address (TRN-14)."

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (dict,),
    "null": (type(None),),
}


def read_tools(folder: Path, file: ToolsFile) -> ToolSet:
    """The tools of a stage, after a check that it is the file that the engine wrote."""
    path = folder / file.path
    if not path.is_file() or file_digest(path) != file.sha256:
        raise WorkerFailure(
            "tools_changed",
            f"The file {file.path} is missing or was changed after the run was prepared.",
            "Start the run again, so that the tools are written again.",
        )
    return ToolSet.model_validate_json(path.read_text(encoding="utf-8"))


def _canonical(values: Mapping[str, Any]) -> str:
    return json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fits(value: Any, kinds: Any) -> bool:
    for kind in kinds if isinstance(kinds, list) else [kinds]:
        wanted = _TYPES.get(kind, (object,))
        # True is an int in Python, and never a number in JSON.
        if isinstance(value, bool) and kind not in ("boolean",):
            continue
        if isinstance(value, wanted):
            return True
    return False


def values_problem(tool: SimulatedTool, values: object) -> str | None:
    """What is wrong with the values of a call, in a sentence for the model. None: nothing."""
    if not isinstance(values, Mapping):
        return f"The values of {tool.name} must be an object with names."
    properties = tool.properties
    takes = ", ".join(sorted(properties)) or "nothing"
    for name in values:
        if name not in properties:
            return f"{tool.name} takes no value '{name}'. It takes: {takes}."
    required = tool.parameters.get("required", [])
    for name in required if isinstance(required, list) else []:
        if name not in values:
            return f"{tool.name} needs the value '{name}'."
    for name, value in values.items():
        schema = properties[name]
        if "type" in schema and not _fits(value, schema["type"]):
            return f"The value '{name}' of {tool.name} must be of the type {schema['type']}."
        choices = schema.get("enum")
        if isinstance(choices, list) and value not in choices:
            allowed = ", ".join(json.dumps(one, ensure_ascii=False) for one in choices)
            return f"The value '{name}' of {tool.name} must be one of: {allowed}."
    return None


class Simulator:
    """Answers each call from the tool set, or with an error. `test` gives also the answers that
    training never sees."""

    def __init__(self, tool_set: ToolSet, *, test: bool) -> None:
        self.tool_set = tool_set
        self.test = test
        self.by_name = {tool.name: tool for tool in tool_set.tools}
        self.answers: dict[str, dict[str, ToolAnswer]] = {}
        for tool in tool_set.tools:
            known = self.answers.setdefault(tool.name, {})
            for answer in tool.answers:
                if test or not answer.test_only:
                    known.setdefault(_canonical(answer.when), answer)
        self.unseen = 0
        """Answers that only the test gives, since this was last set to 0."""

    def look_up(self, name: object, values: object) -> tuple[str, ToolAnswerKind]:
        """The answer as the model reads it, and where it comes from. It changes nothing."""
        tool = self.by_name.get(name) if isinstance(name, str) else None
        if tool is None:
            names = ", ".join(sorted(self.by_name))
            return _error(f"There is no tool '{name}'. The tools are: {names}.")
        if problem := values_problem(tool, values):
            return _error(problem)
        assert isinstance(values, Mapping)
        answer = self.answers[tool.name].get(_canonical(values))
        otherwise = tool.otherwise
        if answer is None and otherwise is not None and (self.test or not otherwise.test_only):
            answer = otherwise
        if answer is None:
            return _error(NO_ANSWER)
        if answer.error is not None:
            text = json.dumps({"error": answer.error}, ensure_ascii=False)
        else:
            text = json.dumps(answer.result, ensure_ascii=False)
        return text, answer.kind

    def answer(self, name: object, values: object) -> tuple[str, ToolAnswerKind]:
        """As `look_up`, and counts the answers that the model never saw in training."""
        text, kind = self.look_up(name, values)
        if kind is ToolAnswerKind.TEST_ONLY:
            self.unseen += 1
        return text, kind

    def tools(self) -> list[SimulatedCall]:
        """For TRL: one tool for each of the set."""
        return [SimulatedCall(self, tool) for tool in self.tool_set.tools]


def _error(text: str) -> tuple[str, ToolAnswerKind]:
    return json.dumps({"error": text}, ensure_ascii=False), ToolAnswerKind.ERROR


class SimulatedCall(dict[str, Any]):
    """A tool as TRL 1.20.0 takes it: the chat template reads it as the JSON schema that it is
    (`apply_chat_template` takes a dict as it is), and the tool loop calls it by `__name__`."""

    def __init__(self, simulator: Simulator, tool: SimulatedTool) -> None:
        super().__init__(tool.for_template())
        self.__name__ = tool.name
        self.simulator = simulator

    def __call__(self, **values: Any) -> str:
        return self.simulator.answer(self.__name__, values)[0]

    def __hash__(self) -> int:  # type: ignore[override]
        # TRL keeps tools in lists and compares them with `in`.
        return id(self)

    def __eq__(self, other: object) -> bool:
        return other is self


# What the model said


@dataclass(slots=True)
class Talk:
    """One conversation of the model with the simulator."""

    messages: list[dict[str, Any]]
    """Only what came after the question: the answers of the model and of the tools."""
    calls: int
    refused: int
    """Calls that the simulator answered with an error of its own."""
    unfinished: bool

    @property
    def last(self) -> str:
        if not self.messages:
            return ""
        content = self.messages[-1].get("content")
        return content if isinstance(content, str) else ""


def _calls_of(message: Mapping[str, Any]) -> list[tuple[object, object]]:
    out = []
    for call in message.get("tool_calls") or []:
        function = call.get("function", call) if isinstance(call, Mapping) else {}
        out.append((function.get("name"), function.get("arguments")))
    return out


def talk_of(messages: Sequence[Mapping[str, Any]], simulator: Simulator) -> Talk:
    """What TRL hands the reward function: the answers of the model, with the tool answers
    between them. The calls of the last answer were not carried out when it reached the limit
    of turns."""
    calls = refused = 0
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for name, values in _calls_of(message):
            calls += 1
            refused += simulator.look_up(name, values)[1] is ToolAnswerKind.ERROR
    last = messages[-1] if messages else {}
    unfinished = last.get("role") == "assistant" and bool(last.get("tool_calls"))
    return Talk([dict(one) for one in messages], calls, refused, unfinished)


def sample_messages(
    prompt: Sequence[Mapping[str, Any]], talk: Talk, simulator: Simulator, longest: int
) -> tuple[SampleMessage, ...]:
    """The whole conversation for the run screen, each tool answer with where it came from."""
    out = []
    waiting: list[tuple[object, object]] = []
    for message in [*prompt, *talk.messages]:
        role = str(message.get("role", ""))
        content = message.get("content")
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        kind = None
        if role == "tool":
            name, values = waiting.pop(0) if waiting else (message.get("name"), None)
            kind = simulator.look_up(name, values)[1] if values is not None else None
        calls = _calls_of(message) if role == "assistant" else []
        waiting.extend(calls)
        out.append(
            SampleMessage(
                role=role,
                content=text[:longest],
                name=message.get("name") if role == "tool" else None,
                tool_calls=tuple(
                    SampleCall(
                        name=str(name),
                        arguments=json.dumps(values, ensure_ascii=False)[:longest],
                    )
                    for name, values in calls
                ),
                simulated=kind,
            )
        )
    return tuple(out)


# No network


@contextmanager
def no_network() -> Iterator[None]:
    """While an agent trains, no connection to a network address can be made in this process:
    not by a tool, not by a library. Connections between the parts of this process, over local
    sockets of the operating system, still work."""
    blocked = (socket.AF_INET, socket.AF_INET6)
    original = {name: getattr(socket.socket, name) for name in ("connect", "connect_ex", "sendto")}
    module = {name: getattr(socket, name) for name in ("create_connection", "getaddrinfo")}

    def refuse(*_: object, **__: object) -> Any:
        raise ConnectionRefusedError(NETWORK_REFUSED)

    def guarded(name: str) -> Any:
        def call(self: socket.socket, *arguments: Any, **named: Any) -> Any:
            if self.family in blocked:
                refuse()
            return original[name](self, *arguments, **named)

        return call

    for name in original:
        setattr(socket.socket, name, guarded(name))
    for name in module:
        setattr(socket, name, refuse)
    try:
        yield
    finally:
        for name, value in original.items():
            setattr(socket.socket, name, value)
        for name, value in module.items():
            setattr(socket, name, value)
