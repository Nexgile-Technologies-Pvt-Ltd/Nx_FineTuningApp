"""Routes for custom training scripts (TRN-16)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated

import anyio
from fastapi import APIRouter, Request
from pydantic import Field

from nx_engine.contracts.security import Security
from nx_engine.contracts.training import MAX_SCRIPT_BYTES, ScriptError
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .scripts import BlockFrom, Level, Rule, Script
from .service import service

router = APIRouter()


class WheelView(ContractModel):
    name: str
    version: str


class HoleView(ContractModel):
    """A known security hole of a dependency."""

    package: str
    version: str
    id: str
    level: Level
    summary: str
    fixed_in: list[str]


class ProblemView(ContractModel):
    code: str
    detail: str
    next_step: str | None


class ScriptView(ContractModel):
    id: Id
    project_id: Id
    name: str
    digest: str
    entry: str
    gpus: int
    silence_minutes: int
    wheels: list[WheelView]
    holes: list[HoleView]
    checked_at: UtcDatetime | None
    """When the dependencies were last checked for known holes. None: never."""
    check_problem: str | None
    """Why the last check could not be done."""
    added_by: str
    added_at: UtcDatetime
    problems: list[ProblemView]
    """What keeps it from running now."""
    run_file_lines: str
    """The lines that a run file needs to use this script."""


class ScriptRuleView(ContractModel):
    """The admin's rule for custom scripts in this workspace."""

    allowed: bool
    max_gpus: int
    block_from: BlockFrom
    block_unchecked: bool
    changed_by: str | None
    changed_at: UtcDatetime | None


class ScriptList(ContractModel):
    scripts: list[ScriptView]
    rule: ScriptRuleView


class ScriptRuleChange(ContractModel):
    allowed: bool
    max_gpus: Annotated[int, Field(ge=1, le=8)]
    block_from: BlockFrom
    block_unchecked: bool


def _who() -> str:
    return registry.get(Security).identity.current().name


def _view(script: Script) -> ScriptView:
    return ScriptView(
        id=script.id,
        project_id=script.project_id,
        name=script.name,
        digest=script.digest,
        entry=script.entry,
        gpus=script.gpus,
        silence_minutes=script.silence_minutes,
        wheels=[WheelView(name=name, version=version) for name, version in script.wheels],
        holes=[
            HoleView(
                package=hole.package,
                version=hole.version,
                id=hole.id,
                level=hole.level,
                summary=hole.summary,
                fixed_in=list(hole.fixed_in),
            )
            for hole in script.holes
        ],
        checked_at=script.checked_at,
        check_problem=script.check_problem,
        added_by=script.added_by,
        added_at=script.added_at,
        problems=[
            ProblemView(code=problem.code, detail=problem.detail, next_step=problem.next_step)
            for problem in script.problems
        ],
        run_file_lines=(
            f"script:\n  name: {_quoted(script.name)}\n  digest: {script.digest}\n"
            f"  gpus: {script.gpus}\n"
        ),
    )


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rule_view(rule: Rule) -> ScriptRuleView:
    return ScriptRuleView(
        allowed=rule.allowed,
        max_gpus=rule.max_gpus,
        block_from=rule.block_from,
        block_unchecked=rule.block_unchecked,
        changed_by=rule.changed_by,
        changed_at=rule.changed_at,
    )


@router.post(
    "/projects/{project_id}/scripts",
    status_code=201,
    openapi_extra={
        "x-right": "build",
        "x-audit": ["training.script_added"],
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        },
    },
)
async def add_script(project_id: Id, request: Request) -> ScriptView:
    """Add a package (`nx.script/v1`, a zip file) as the body. Its dependencies are checked for
    known security holes right away."""
    actor = _who()
    scripts = service().scripts
    with tempfile.TemporaryDirectory(dir=scripts.root(), prefix=".upload-") as temporary:
        archive = Path(temporary) / "package.zip"
        size = 0
        with archive.open("wb") as file:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_SCRIPT_BYTES:
                    raise ScriptError(
                        f"The package is larger than {MAX_SCRIPT_BYTES // 1024**3} GB."
                    )
                file.write(chunk)
        added = await anyio.to_thread.run_sync(
            lambda: scripts.add(project_id, archive, actor=actor)
        )
    return _view(added)


@router.get("/projects/{project_id}/scripts", openapi_extra={"x-right": "look"})
def list_scripts(project_id: Id) -> ScriptList:
    """The scripts of a project, the newest first, with the admin's rule."""
    scripts = service().scripts
    return ScriptList(
        scripts=[_view(script) for script in scripts.list(project_id)],
        rule=_rule_view(scripts.rule()),
    )


@router.get("/scripts/{script_id}", openapi_extra={"x-right": "look"})
def get_script(script_id: Id) -> ScriptView:
    """One custom training script: its packages, their known holes, and what keeps it from running."""
    return _view(service().scripts.get(script_id))


@router.post(
    "/scripts/{script_id}/check",
    openapi_extra={"x-right": "build", "x-audit": ["training.script_checked"]},
)
def check_script(script_id: Id) -> ScriptView:
    """Ask the database of security holes again, for example after new holes became known."""
    return _view(service().scripts.check_holes(script_id))


@router.delete(
    "/scripts/{script_id}",
    status_code=204,
    openapi_extra={"x-right": "build", "x-audit": ["training.script_removed"]},
)
def remove_script(script_id: Id) -> None:
    """Runs that used it keep their own copy."""
    service().scripts.remove(script_id)


@router.get("/script-rule", openapi_extra={"x-right": "look"})
def get_script_rule() -> ScriptRuleView:
    """The admin's rule for custom training scripts: whether they may run, on how many GPUs, and which holes block them."""
    return _rule_view(service().scripts.rule())


@router.put(
    "/script-rule",
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["training.script_rule_changed"]},
)
def set_script_rule(body: ScriptRuleChange) -> ScriptRuleView:
    """Allow custom scripts, and say how many GPUs they may use and which known holes block
    them."""
    rule = Rule(
        allowed=body.allowed,
        max_gpus=body.max_gpus,
        block_from=body.block_from,
        block_unchecked=body.block_unchecked,
    )
    return _rule_view(service().scripts.set_rule(rule, actor=_who()))
