"""What the guide keeps for a model line, and how it gets the facts for `guide.work_out`."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.compute import Compute, Gpu, Target, TargetKind
from nx_engine.contracts.fit import Fit, FitVerdict, RunKind, StartDecision
from nx_engine.contracts.projects import ModelLine, ProjectsError, Stage
from nx_engine.contracts.security import Audit
from nx_engine.core import db, events, registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import utc_now

from . import guide
from .guide import Computer, Facts, Guide, GuideStart, GuideStepId
from .models import GuideRow, LineRow
from .pipeline import Answer
from .service import CHANGED, ProjectsService

log = logging.getLogger(__name__)


class StepIsSeenError(ProjectsError):
    code = "projects.guide_step_is_seen"
    status = 409
    next_step = "Open the step and finish it there. The guide then goes on by itself."


@dataclass(frozen=True, slots=True, kw_only=True)
class GuideOfALine:
    line: ModelLine
    is_sample: bool
    guide: Guide
    started_at: datetime | None
    """None: nobody has started the guide for this line."""
    is_open: bool
    """True while the guide is shown above the screens."""


def of_line(service: ProjectsService, line_id: str) -> GuideOfALine:
    line = service.get_line(line_id)
    with db.read_session() as session:
        row = session.get(GuideRow, line_id)
        said = _said(row)
        starts_from = GuideStart(row.starts_from) if row and row.starts_from else None
        started_at = row.started_at if row else None
        is_open = bool(row and row.is_open)
    is_sample = service.get(line.project_id).is_sample
    if starts_from is None and is_sample:
        starts_from = GuideStart.EXAMPLES
    verdict, decision, has_fit_check = _fit(line_id)
    facts = Facts(
        line=line,
        stages=service.pipeline(line_id, said),
        said=said,
        has_fit_check=has_fit_check,
        verdict=verdict,
        decision=decision,
        computer=_computer(),
        starts_from=starts_from,
    )
    return GuideOfALine(
        line=line,
        is_sample=is_sample,
        guide=guide.work_out(facts),
        started_at=started_at,
        is_open=is_open,
    )


def open_in(service: ProjectsService, project_id: str) -> GuideOfALine | None:
    """The guide that is shown above the screens of this project."""
    service.get(project_id)
    with db.read_session() as session:
        line_id = session.scalar(
            select(GuideRow.line_id)
            .join(LineRow, LineRow.id == GuideRow.line_id)
            .where(
                LineRow.project_id == project_id,
                LineRow.archived_at.is_(None),
                GuideRow.is_open.is_(True),
            )
            .order_by(GuideRow.opened_at.desc())
            .limit(1)
        )
    return None if line_id is None else of_line(service, line_id)


def change(
    service: ProjectsService, line_id: str, *, is_open: bool, starts_from: GuideStart | None
) -> GuideOfALine:
    """Start, leave or go on with the guide. Nothing that was done is lost by this."""
    line = service.require_writable(line_id)
    now = utc_now()
    with db.session() as session:
        row = _row(session, line_id, now)
        if is_open:
            # One guide at a time, or two of them would stand above each screen.
            others = select(LineRow.id).where(LineRow.project_id == line.project_id)
            session.execute(
                update(GuideRow)
                .where(GuideRow.line_id.in_(others), GuideRow.line_id != line_id)
                .values(is_open=False)
            )
            row.opened_at = now
        row.is_open = is_open
        if starts_from is not None:
            row.starts_from = starts_from.value
        _record(session, line, "guide_changed", open=is_open, starts_from=row.starts_from)
    return of_line(service, line_id)


def say(
    service: ProjectsService, line_id: str, step: GuideStepId, *, is_done: bool
) -> GuideOfALine:
    """The user says that a step is done which the app cannot see, or takes that back."""
    line = service.require_writable(line_id)
    unseen = {
        one.status.stage.value
        for one in service.pipeline(line_id)
        if one.answer is not Answer.MODULE
    }
    if step.value not in unseen:
        raise StepIsSeenError("The app sees by itself whether this step is done.")
    now = utc_now()
    with db.session() as session:
        row = _row(session, line_id, now)
        # A new dictionary, because SQLAlchemy does not look into the old one.
        said = {name: at for name, at in row.said.items() if name != step.value}
        row.said = said | ({step.value: now.isoformat()} if is_done else {})
        _record(session, line, "guide_step_said", step=step.value, done=is_done)
    return of_line(service, line_id)


def _row(session: Session, line_id: str, now: datetime) -> GuideRow:
    row = session.get(GuideRow, line_id)
    if row is None:
        row = GuideRow(line_id=line_id, is_open=False, said={}, started_at=now, opened_at=now)
        session.add(row)
    return row


def _record(session: Session, line: ModelLine, action: str, **details: str | bool | None) -> None:
    registry.get(Audit).record(
        f"projects.{action}",
        "line",
        line.id,
        details,
        project_id=line.project_id,
        session=session,
    )
    events.publish(CHANGED, {"project_id": line.project_id, "line_id": line.id, "action": action})


def _said(row: GuideRow | None) -> dict[Stage, datetime]:
    return {Stage(name): datetime.fromisoformat(at) for name, at in row.said.items()} if row else {}


# --- What other modules know -----------------------------------------------------------------------


def _fit(line_id: str) -> tuple[FitVerdict | None, StartDecision | None, bool]:
    try:
        fit = registry.get(Fit)
    except NotAvailableError:
        return None, None, False
    return fit.latest_verdict(line_id), fit.may_start(line_id, RunKind.TUNE), True


def _computer() -> Computer:
    """Whether a model can be trained here, or on a GPU server that the user has added."""
    try:
        compute = registry.get(Compute)
        gpus = compute.probe().machine.gpus
        servers = [one for one in compute.targets() if one.kind is not TargetKind.LOCAL]
    except NotAvailableError:
        return Computer(can_train=None)
    except Exception:
        # The guide does not stop because of a check that did not work. The training looks again.
        log.exception("The guide could not find out whether this computer can train.")
        return Computer(can_train=None)
    if any(gpu.can_train for gpu in gpus) or any(one.is_reachable is not False for one in servers):
        return Computer(can_train=True)
    return _cannot_train(gpus, servers)


def _cannot_train(gpus: Sequence[Gpu], servers: Sequence[Target]) -> Computer:
    if servers:
        first = servers[0]
        return Computer(
            can_train=False,
            reason=f"This computer cannot train a model, and the GPU server “{first.name}” does "
            f"not answer. {first.problem or ''}".strip(),
            next_step=first.next_step or "Check the server on the page “Compute”.",
        )
    problem = next((gpu.problem for gpu in gpus if gpu.problem), None)
    return Computer(
        can_train=False,
        reason=f"This computer cannot train a model. "
        f"{problem or 'It has no graphics card that the training can use.'}",
        next_step="Add a GPU server on the page “Compute”, or stop here. What you have prepared "
        "stays, and you can go on later.",
    )
