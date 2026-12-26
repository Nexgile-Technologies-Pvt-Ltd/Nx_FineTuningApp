"""Routes of the guide for a new model line, and of the practice project (WS-6)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Response

from nx_engine.core.types import ContractModel, Id, UtcDatetime

from . import guides, sample
from .guide import GuideStart, GuideState, GuideStepId, GuideStop
from .service import current

router = APIRouter()


class GuideStepView(ContractModel):
    """One step of the guide, as its module sees it now."""

    id: GuideStepId
    number: int
    title: str
    state: GuideState
    reason: str
    next_step: str | None
    missing: list[str]
    """What the fit check still needs for an answer."""
    screen_path: str | None
    """The screen of this step, when its module names one."""
    changed_at: UtcDatetime | None
    asks_user: bool
    """The user says here that this step is done, or skips it."""
    can_skip: bool
    """With `asks_user`: the user can skip this step. The app does not have it, or practice does
    not need it."""
    said_at: UtcDatetime | None


class GuideView(ContractModel):
    """The way through one model line, from the task to the live checks."""

    line_id: Id
    line_name: str
    project_id: Id
    is_sample: bool
    started_at: UtcDatetime | None
    """Empty until somebody starts the guide for this line."""
    is_open: bool
    """The guide is shown above the screens of this project."""
    starts_from: GuideStart
    steps: list[GuideStepView]
    current: GuideStepId | None
    """The step to do now. Empty when every step is done."""
    stop: GuideStop | None
    """Set when the guide goes no further than the current step."""
    cannot_train_because: str | None
    """Set when neither this computer nor a GPU server can train a model."""


class OpenGuide(ContractModel):
    guide: GuideView | None


class GuideChange(ContractModel):
    is_open: bool
    starts_from: GuideStart | None = None
    """What the user has. Left out, it stays as it is."""


class GuideStepSaid(ContractModel):
    is_done: bool


class SampleLine(ContractModel):
    """Where to practise."""

    project_id: Id
    line_id: Id


@router.get("/lines/{line_id}/guide", openapi_extra={"x-right": "look"})
def get_guide(line_id: Id) -> GuideView:
    """Say what comes next for a model line. Each step is asked from its own module, now."""
    return _view(guides.of_line(current(), line_id))


@router.put(
    "/lines/{line_id}/guide",
    openapi_extra={"x-right": "build", "x-audit": ["projects.guide_changed"]},
)
def change_guide(line_id: Id, body: GuideChange) -> GuideView:
    """Start the guide, leave it, or go on with it. Nothing that was done is lost."""
    return _view(
        guides.change(current(), line_id, is_open=body.is_open, starts_from=body.starts_from)
    )


@router.put(
    "/lines/{line_id}/guide/steps/{step}",
    openapi_extra={"x-right": "build", "x-audit": ["projects.guide_step_said"]},
)
def say_guide_step(line_id: Id, step: GuideStepId, body: GuideStepSaid) -> GuideView:
    """Say that a step is done which the app cannot see by itself, or skip a step that is not
    needed. With `is_done` false, take that back."""
    return _view(guides.say(current(), line_id, step, is_done=body.is_done))


@router.get(
    "/lines/{line_id}/guide/files/{name}",
    response_class=Response,
    responses={200: {"description": "Made-up rows. Each says so.", "content": {"text/plain": {}}}},
    openapi_extra={"x-right": "look"},
)
def get_guide_file(
    line_id: Id, name: Annotated[str, Path(description="`examples` or `cases`.")]
) -> Response:
    """Return a file to practise with. Only the practice project has them."""
    file = sample.file_for(current(), line_id, name)
    return Response(
        file.content,
        media_type=file.media_type,
        headers={"Content-Disposition": f'attachment; filename="{file.name}"'},
    )


@router.post(
    "/sample",
    openapi_extra={
        "x-right": "manage everywhere",
        "x-audit": ["projects.project_created", "projects.line_created"],
    },
)
def open_sample() -> SampleLine:
    """Open the practice project. It is made at the first call, and found again after that."""
    line = sample.open_project(current())
    return SampleLine(project_id=line.project_id, line_id=line.id)


@router.get("/{project_id}/guide", openapi_extra={"x-right": "look"})
def get_open_guide(project_id: Id) -> OpenGuide:
    """Return the guide that is shown above the screens of this project, if there is one."""
    found = guides.open_in(current(), project_id)
    return OpenGuide(guide=None if found is None else _view(found))


def _view(found: guides.GuideOfALine) -> GuideView:
    guide = found.guide
    return GuideView(
        line_id=found.line.id,
        line_name=found.line.name,
        project_id=found.line.project_id,
        is_sample=found.is_sample,
        started_at=found.started_at,
        is_open=found.is_open,
        starts_from=guide.starts_from,
        steps=[
            GuideStepView(
                id=step.id,
                number=number,
                title=step.title,
                state=step.state,
                reason=step.reason,
                next_step=step.next_step,
                missing=list(step.missing),
                screen_path=step.screen_path,
                changed_at=step.changed_at,
                asks_user=step.asks_user,
                can_skip=step.can_skip,
                said_at=step.said_at,
            )
            for number, step in enumerate(guide.steps, 1)
        ],
        current=guide.current,
        stop=guide.stop,
        cannot_train_because=guide.computer.reason if guide.computer.can_train is False else None,
    )
