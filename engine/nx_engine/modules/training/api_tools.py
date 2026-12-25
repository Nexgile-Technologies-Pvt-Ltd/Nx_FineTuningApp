"""Routes for the simulated tools of tool-using agents (TRN-14)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.training import MAX_TOOL_SET_BYTES, ToolsRef
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .service import service
from .tools import ToolSetInfo

router = APIRouter()

DEFAULT_TURNS = ToolsRef.model_fields["max_turns"].default


class ToolSetBody(ContractModel):
    project_id: Id
    line_id: Id
    name: Annotated[str, Field(min_length=1, max_length=200)]
    dataset_version_id: Id | None = None
    """Its conversations give the tools that they call, and the answers that they recorded."""
    file: Annotated[str, Field(max_length=MAX_TOOL_SET_BYTES)] | None = None
    """The text of an `nx.tools/v1` file. Its descriptions and answers come first."""


class ToolView(ContractModel):
    name: str
    description: str
    parameters: list[str]
    required: list[str]
    answers: int
    test_only: int
    """Recorded in the validation part, and given only in the test."""
    made_up: int
    """Written by a person, not recorded."""
    otherwise: bool
    """It has a made-up answer for values without one. Otherwise they get an error."""


class ToolSetView(ContractModel):
    id: Id
    project_id: Id
    line_id: Id
    name: str
    digest: str
    dataset_version_id: Id | None
    tools: list[ToolView]
    answers: int
    test_only: int
    made_up: int
    hidden_secrets: int
    """Keys and passwords in recorded calls, replaced by `[secret]`."""
    notes: list[str]
    made_by: str
    made_at: UtcDatetime
    tools_ref: dict[str, object]
    """What a run file names under `stages[].tools`, with the default limit of turns."""


class ToolSetList(ContractModel):
    items: list[ToolSetView]


class ToolSetFile(ContractModel):
    text: str
    """The tool set as `nx.tools/v1`, with the recorded answers."""


def _view(info: ToolSetInfo) -> ToolSetView:
    tools = []
    for tool in info.tool_set.tools:
        required = tool.parameters.get("required", [])
        tools.append(
            ToolView(
                name=tool.name,
                description=tool.description,
                parameters=list(tool.properties),
                required=[str(one) for one in required] if isinstance(required, list) else [],
                answers=len(tool.answers),
                test_only=sum(one.test_only for one in tool.answers),
                made_up=sum(one.made_up for one in tool.answers),
                otherwise=tool.otherwise is not None,
            )
        )
    return ToolSetView(
        id=info.id,
        project_id=info.project_id,
        line_id=info.line_id,
        name=info.name,
        digest=info.digest,
        dataset_version_id=info.dataset_version_id,
        tools=tools,
        answers=info.tool_set.answer_count,
        test_only=info.test_only,
        made_up=info.made_up,
        hidden_secrets=info.hidden_secrets,
        notes=list(info.notes),
        made_by=info.made_by,
        made_at=info.made_at,
        tools_ref=info.ref(DEFAULT_TURNS).model_dump(mode="json"),
    )


@router.post(
    "/tool-sets",
    openapi_extra={"x-right": "build", "x-audit": ["training.tool_set_made"]},
)
def make_tool_set(body: ToolSetBody) -> ToolSetView:
    """Simulated tools from the recorded calls of a dataset version, from a file, or both."""
    return _view(
        service().tools.make(
            project_id=body.project_id,
            line_id=body.line_id,
            name=body.name,
            dataset_version_id=body.dataset_version_id,
            written=body.file,
        )
    )


@router.get("/tool-sets", openapi_extra={"x-right": "read_content"})
def list_tool_sets(line_id: Id) -> ToolSetList:
    """The tools of a model line, the newest first. Their descriptions can come from rows."""
    return ToolSetList(items=[_view(one) for one in service().tools.of_line(line_id)])


@router.get("/tool-sets/{tool_set_id}", openapi_extra={"x-right": "read_content"})
def get_tool_set(tool_set_id: Id) -> ToolSetView:
    """One set of simulated tools: each tool, its answers, and what was replaced or left out."""
    return _view(service().tools.get(tool_set_id))


@router.get("/tool-sets/{tool_set_id}/file", openapi_extra={"x-right": "read_content"})
def get_tool_set_file(tool_set_id: Id) -> ToolSetFile:
    """With the recorded answers, which are text of the customer's conversations."""
    return ToolSetFile(text=service().tools.get(tool_set_id).tool_set.text())
