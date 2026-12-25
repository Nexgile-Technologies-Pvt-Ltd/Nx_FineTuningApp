"""Simulated tools for tool-using agents (TRN-14).

A tool set (`nx.tools/v1`) holds the description of each tool and the answers that a simulator
gives for exactly these values. The engine makes one from the recorded calls in the conversations
of a dataset version (a replay), from a file that a person wrote, or from both. Answers recorded
in the validation part are given only in the test, so the model is tested on tool answers that it
has not seen. Keys and passwords in recorded calls are replaced before anybody uses them.

A tool set names no address and no command. The worker only looks answers up in it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.datasets import DatasetRow, Datasets, Split
from nx_engine.contracts.security import AuditResult, Security
from nx_engine.contracts.training import (
    MAX_TOOL_ANSWERS,
    MAX_TOOLS,
    SimulatedTool,
    ToolAnswer,
    ToolSet,
    ToolsRef,
    TrainingError,
    hide_secrets,
    read_tool_set,
)
from nx_engine.core import db
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .models import ToolSetRow

_KEPT_WORDS = ("type", "description", "enum", "items", "properties", "required", "default", "title")
_JSON_TYPES = {
    bool: "boolean",
    int: "integer",
    float: "number",
    str: "string",
    list: "array",
    dict: "object",
    type(None): "null",
}


@dataclass(slots=True)
class Replay:
    """What the recorded calls of a dataset version gave."""

    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The descriptions that the rows recorded, by name."""
    answers: dict[str, dict[str, ToolAnswer]] = field(default_factory=dict)
    """The answers of each tool, by the values of the call as canonical JSON."""
    seen: dict[str, set[str]] = field(default_factory=dict)
    """Values that the training part recorded. Their answers are never kept for the test."""
    hidden_secrets: int = 0
    unreadable: int = 0
    """Calls whose values are not a JSON object, or that have no answer of the tool."""


@dataclass(frozen=True, slots=True)
class ToolSetInfo:
    id: str
    project_id: str
    line_id: str
    name: str
    digest: str
    tool_set: ToolSet
    dataset_version_id: str | None
    hidden_secrets: int
    notes: tuple[str, ...]
    """What a person should know about it, such as left-out calls."""
    made_by: str
    made_at: datetime

    @property
    def test_only(self) -> int:
        return sum(one.test_only for tool in self.tool_set.tools for one in tool.answers)

    @property
    def made_up(self) -> int:
        return sum(
            one.made_up
            for tool in self.tool_set.tools
            for one in (*tool.answers, *([tool.otherwise] if tool.otherwise else []))
        )

    def ref(self, max_turns: int) -> ToolsRef:
        return ToolsRef(tool_set_id=self.id, digest=self.digest, max_turns=max_turns)


def _canonical(values: Mapping[str, Any]) -> str:
    return json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _as_json(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _clean_schema(schema: object) -> dict[str, Any]:
    """Only what the simulator checks. A real tool may check more, which the report says."""
    if not isinstance(schema, Mapping):
        return {"type": "object", "properties": {}}
    properties = schema.get("properties")
    kept: dict[str, Any] = {}
    for name, one in (properties if isinstance(properties, Mapping) else {}).items():
        if isinstance(one, Mapping):
            kept[str(name)] = {key: one[key] for key in _KEPT_WORDS if key in one}
            if kept[str(name)].get("type") not in (None, *_JSON_TYPES.values()):
                kept[str(name)].pop("type")
    required = schema.get("required")
    out: dict[str, Any] = {"type": "object", "properties": kept}
    if isinstance(required, list):
        out["required"] = [name for name in required if name in kept]
    return out


def _guessed_schema(answers: Iterable[ToolAnswer]) -> dict[str, Any]:
    """For a tool that the rows call without describing it: the values that they gave."""
    properties: dict[str, Any] = {}
    for answer in answers:
        for name, value in answer.when.items():
            properties.setdefault(name, {"type": _JSON_TYPES.get(type(value), "string")})
    return {"type": "object", "properties": properties}


def _tools_of(row: DatasetRow) -> Iterable[tuple[str, dict[str, Any]]]:
    found = _as_json(row.tools)
    for one in found if isinstance(found, list) else []:
        function = one.get("function", one) if isinstance(one, Mapping) else None
        if isinstance(function, Mapping) and isinstance(function.get("name"), str):
            yield function["name"], dict(function)


def replay(rows: Iterable[DatasetRow]) -> Replay:
    """The recorded calls of conversations, each with the answer that the tool gave."""
    out = Replay()
    for row in rows:
        for name, description in _tools_of(row):
            out.tools.setdefault(name, description)
        answered = {
            message.tool_call_id: message for message in row.messages if message.role == "tool"
        }
        in_test = row.split is not Split.TRAIN
        for message in row.messages:
            for call in message.tool_calls:
                values = _as_json(call.arguments)
                reply = answered.get(call.id)
                if not isinstance(values, dict) or reply is None:
                    out.unreadable += 1
                    continue
                when, hidden = hide_secrets(values)
                result, more = hide_secrets(_as_json(reply.content))
                out.hidden_secrets += hidden + more
                assert isinstance(when, dict)
                key = _canonical(when)
                known = out.answers.setdefault(call.name, {})
                seen = out.seen.setdefault(call.name, set())
                if not in_test:
                    seen.add(key)
                    if key in known and known[key].test_only:
                        known[key] = known[key].model_copy(update={"test_only": False})
                if key not in known:
                    known[key] = ToolAnswer(
                        when=when, result=result, test_only=key not in seen, made_up=False
                    )
    return out


def combine(found: Replay, written: ToolSet | None) -> tuple[ToolSet, list[str]]:
    """The recorded tools, with what a person wrote put first: a tool that both name gets the
    person's description, and the person's answers come before the recorded ones."""
    notes: list[str] = []
    mine = {tool.name: tool for tool in written.tools} if written else {}
    names = [*mine, *(name for name in {**found.tools, **found.answers} if name not in mine)]
    tools = []
    for name in names:
        recorded = list(found.answers.get(name, {}).values())
        if name in mine:
            tool = mine[name]
            known = set(tool.properties)
            fitting = [one for one in recorded if set(one.when) <= known]
            if left := len(recorded) - len(fitting):
                notes.append(
                    f"{left} recorded calls of {name} have values that your description does "
                    "not have, and were left out."
                )
            tools.append(tool.model_copy(update={"answers": (*tool.answers, *fitting)}))
            continue
        description = found.tools.get(name, {})
        text = description.get("description")
        if not isinstance(text, str) or not text.strip():
            text = f"{name}. No description was recorded."
            notes.append(f"{name} has no recorded description. Write one, so the model knows it.")
        schema = (
            _clean_schema(description.get("parameters"))
            if description
            else _guessed_schema(recorded)
        )
        known = set(schema["properties"])
        fitting = [one for one in recorded if set(one.when) <= known]
        if left := len(recorded) - len(fitting):
            notes.append(f"{left} recorded calls of {name} have values that it does not take.")
        tools.append(
            SimulatedTool(
                name=name, description=text[:4000], parameters=schema, answers=tuple(fitting)
            )
        )
    if not tools:
        raise TrainingError(
            "There are no tools: the conversations record no tool calls, and no file was given.",
            code="training.no_tools",
            next_step="Choose a dataset version with recorded tool calls, or write the tools.",
        )
    if len(tools) > MAX_TOOLS:
        raise TrainingError(
            f"{len(tools)} tools are more than {MAX_TOOLS}.",
            code="training.too_many_tools",
            next_step="Keep the tools that the agent needs for this job.",
        )
    if (total := sum(len(tool.answers) for tool in tools)) > MAX_TOOL_ANSWERS:
        raise TrainingError(
            f"{total} tool answers are more than {MAX_TOOL_ANSWERS}.",
            code="training.too_many_tool_answers",
            next_step="Choose a smaller dataset version for the tools.",
        )
    try:
        return ToolSet(tools=tuple(tools)), notes
    except ValueError as error:
        raise TrainingError(
            f"The tools cannot be simulated: {error}",
            code="training.tools_not_valid",
            next_step="Correct the description of the tool that the message names.",
        ) from None


class ToolSets:
    """Makes the tool sets and keeps them, so that a launch can name one by its digest."""

    def __init__(self, datasets: Callable[[], Datasets], security: Callable[[], Security]) -> None:
        self._datasets = datasets
        self._security = security

    def make(
        self,
        *,
        project_id: str,
        line_id: str,
        name: str,
        dataset_version_id: str | None = None,
        written: str | None = None,
    ) -> ToolSetInfo:
        """From the recorded calls of a dataset version, from the text of an `nx.tools/v1` file
        that a person wrote, or from both."""
        if dataset_version_id is None and not written:
            raise TrainingError(
                "Choose a dataset version with recorded tool calls, or give the tools as a file.",
                code="training.no_tools",
                next_step="Give one of the two.",
            )
        mine = None
        if written:
            try:
                mine = read_tool_set(written)
            except ValueError as error:
                raise TrainingError(
                    f"The file of tools is not valid: {error}",
                    code="training.tools_not_valid",
                    next_step="Correct the file. docs/decisions/E14.12.md shows the format.",
                ) from None
        found = Replay()
        if dataset_version_id is not None:
            found = replay(self._datasets().iter_rows(dataset_version_id))
        tool_set, notes = combine(found, mine)
        if found.unreadable:
            notes.insert(
                0,
                f"{found.unreadable} recorded calls had values that are not a JSON object, or no "
                "answer of the tool, and were left out.",
            )
        if found.hidden_secrets:
            notes.insert(
                0,
                f"{found.hidden_secrets} keys or passwords in recorded calls were replaced by "
                "[secret] before anything used them.",
            )
        info = ToolSetInfo(
            id=new_id(),
            project_id=project_id,
            line_id=line_id,
            name=name.strip() or "Tools",
            digest=tool_set.digest,
            tool_set=tool_set,
            dataset_version_id=dataset_version_id,
            hidden_secrets=found.hidden_secrets,
            notes=tuple(notes),
            made_by=self._security().identity.current().name,
            made_at=utc_now(),
        )
        with db.session() as session:
            session.add(
                ToolSetRow(
                    id=info.id,
                    project_id=project_id,
                    line_id=line_id,
                    name=info.name,
                    digest=info.digest,
                    body=tool_set.text(),
                    dataset_version_id=dataset_version_id,
                    hidden_secrets=info.hidden_secrets,
                    notes=list(info.notes),
                    made_by=info.made_by,
                    made_at=info.made_at,
                )
            )
            self._security().audit.record(
                "training.tool_set_made",
                "tool_set",
                info.id,
                {
                    "tools": len(tool_set.tools),
                    "answers": tool_set.answer_count,
                    "test_only": info.test_only,
                    "hidden_secrets": info.hidden_secrets,
                    "from_dataset": dataset_version_id is not None,
                    "written": mine is not None,
                },
                result=AuditResult.SUCCEEDED,
                project_id=project_id,
                session=session,
            )
        return info

    def get(self, tool_set_id: str) -> ToolSetInfo:
        with db.read_session() as session:
            row = session.get(ToolSetRow, tool_set_id)
        if row is None:
            raise TrainingError(
                "These tools do not exist.",
                code="training.tools_not_found",
                status=404,
                next_step="Make the tools again under Training.",
            )
        return _info(row)

    def of_line(self, line_id: str, limit: int = 50) -> list[ToolSetInfo]:
        with db.read_session() as session:
            rows = session.scalars(
                sa.select(ToolSetRow)
                .where(ToolSetRow.line_id == line_id)
                .order_by(ToolSetRow.made_at.desc())
                .limit(limit)
            ).all()
        return [_info(row) for row in rows]

    def require(self, ref: ToolsRef, *, project_id: str, line_id: str) -> ToolSet:
        """The tools that a run file names, after a check that they are these, of this line."""
        try:
            info = self.get(ref.tool_set_id)
        except TrainingError:
            info = None
        if info is None or (info.project_id, info.line_id) != (project_id, line_id):
            raise TrainingError(
                "The run file names tools that this model line does not have.",
                code="training.tools_not_found",
                next_step="Choose tools of this model line, then plan the run again.",
            )
        if info.digest != ref.digest:
            raise TrainingError(
                "The run file names other tools than those kept under this name.",
                code="training.tools_changed",
                next_step="Take the digest of the tools as the engine shows it.",
            )
        return info.tool_set


def _info(row: ToolSetRow) -> ToolSetInfo:
    return ToolSetInfo(
        id=row.id,
        project_id=row.project_id,
        line_id=row.line_id,
        name=row.name,
        digest=row.digest,
        tool_set=ToolSet.model_validate_json(row.body),
        dataset_version_id=row.dataset_version_id,
        hidden_secrets=row.hidden_secrets,
        notes=tuple(row.notes),
        made_by=row.made_by,
        made_at=row.made_at,
    )
