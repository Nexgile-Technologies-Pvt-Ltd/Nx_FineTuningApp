"""Which agents are captured, and whether capture can work at all (TRC-1, TRC-3).

Capture is off for every agent until a person switches it on. When personal data cannot be
removed, there are no rules for the gateway, so it stops making copies and the traffic goes on.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update

from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.traces import (
    TOPIC_CAPTURE_CHANGED,
    CaptureRule,
    Origin,
    TracesError,
)
from nx_engine.modules.traces.models import CaptureRow, TraceRow
from nx_engine.modules.traces.ports import Ports

log = logging.getLogger(__name__)

#: Proposed. Long enough to look at a week or two, and short for what people wrote.
DEFAULT_KEEP_DAYS = 30
MOST_KEEP_DAYS = 3650
LONGEST_REASON = 300

STOPPED = (
    "Personal data could not be removed from a request, so capture has stopped. The app tries it"
    " again every minute, and the agents go on working."
)
OFF = "Capture is off for every agent of this project."

_SAMPLE = "Please write to ada.sample@example.com about the storm claim."


class InvalidCaptureError(TracesError):
    code = "traces.capture_not_valid"
    next_step = "Change the marked field, then save again."


class NoSuchAgentError(TracesError):
    code = "traces.agent_not_found"
    status = 404
    next_step = "Add the agent under Router first."


@dataclass(frozen=True, slots=True, kw_only=True)
class CaptureChoice:
    """What a person chooses for one agent."""

    is_on: bool = False
    needs_yes: bool = True
    reason: str = ""
    """Why everybody who uses this agent agreed. Needed when no request has to say yes."""
    keep_days: int = DEFAULT_KEEP_DAYS
    local_only: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentCapture:
    agent_id: str
    agent_name: str
    project_id: str
    choice: CaptureChoice
    changed_by: str | None
    changed_at: datetime | None


@dataclass(frozen=True, slots=True)
class _Stop:
    project_id: str
    at: datetime


class Capture:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports
        self._lock = threading.Lock()
        self._stop: _Stop | None = None

    # What is chosen

    def agents(self, project_id: str | None = None) -> Sequence[AgentCapture]:
        rows = self.rows()
        return [
            AgentCapture(
                agent_id=agent.id,
                agent_name=agent.name,
                project_id=agent.project_id,
                choice=choice_of(row) if (row := rows.get(agent.id)) else CaptureChoice(),
                changed_by=row.changed_by if row else None,
                changed_at=row.changed_at if row else None,
            )
            for agent in self._ports.router().list_agents(project_id)
            if agent.archived_at is None
        ]

    def rows(self) -> Mapping[str, CaptureRow]:
        with self._ports.read_session() as session:
            return {row.agent_id: row for row in session.scalars(select(CaptureRow))}

    def change(self, agent_id: str, choice: CaptureChoice) -> None:
        try:
            agent = self._ports.router().get_agent(agent_id)
        except RouterNotFoundError:
            raise NoSuchAgentError("This agent is not there.") from None
        reason = " ".join(choice.reason.split())
        if not 1 <= choice.keep_days <= MOST_KEEP_DAYS:
            raise InvalidCaptureError(f"Choose from 1 to {MOST_KEEP_DAYS:,} days.")
        if choice.is_on and not choice.needs_yes and not reason:
            raise InvalidCaptureError(
                "Write down why everybody who uses this agent has agreed.",
                next_step="Write the reason, or let each request say yes.",
            )
        if len(reason) > LONGEST_REASON:
            raise InvalidCaptureError(f"Write the reason in at most {LONGEST_REASON} characters.")
        actor = self._ports.security.identity.current()
        with self._ports.session() as session:
            row = session.get(CaptureRow, agent_id)
            if row is None:
                row = CaptureRow(agent_id=agent_id)
                session.add(row)
            row.project_id = agent.project_id
            row.is_on, row.needs_yes = choice.is_on, choice.needs_yes
            row.reason, row.keep_days = reason, choice.keep_days
            row.local_only = choice.local_only
            row.changed_by, row.changed_at = actor.name, self._ports.now()
            shorter = [
                {"id": trace_id, "keep_until": at + timedelta(days=choice.keep_days)}
                for trace_id, at, until in session.execute(
                    select(TraceRow.id, TraceRow.at, TraceRow.keep_until).where(
                        TraceRow.agent_id == agent_id, TraceRow.origin == Origin.GATEWAY
                    )
                )
                if until > at + timedelta(days=choice.keep_days)
            ]
            if shorter:
                session.execute(update(TraceRow), shorter)
            if choice.local_only:
                session.execute(
                    update(TraceRow)
                    .where(TraceRow.agent_id == agent_id, TraceRow.origin == Origin.GATEWAY)
                    .values(local_only=True)
                )
            self._ports.security.audit.record(
                "traces.capture_changed",
                "agent",
                agent_id,
                {
                    "is_on": choice.is_on,
                    "needs_yes": choice.needs_yes,
                    "reason": reason,
                    "keep_days": choice.keep_days,
                    "local_only": choice.local_only,
                    "shortened_count": len(shorter),
                },
                project_id=agent.project_id,
                session=session,
            )
        self._ports.publish(TOPIC_CAPTURE_CHANGED, {"agent_id": agent_id})

    # What the gateway gets

    def rules(self) -> Mapping[str, CaptureRule]:
        if self.problem() is not None:
            return {}
        return {
            row.agent_id: CaptureRule(agent_id=row.agent_id, needs_yes=row.needs_yes)
            for row in self.rows().values()
            if row.is_on
        }

    def why_none(self, project_id: str) -> str | None:
        on = [row for row in self.rows().values() if row.is_on and row.project_id == project_id]
        return self.problem() if on else OFF

    # Whether it works

    def problem(self) -> str | None:
        return self._ports.cleaner.problem() or (STOPPED if self._stop is not None else None)

    def cleaning_works(self, project_id: str) -> bool:
        """After a failure: was it this one request, or does the clean-up not work at all?"""
        try:
            cleaned = self._ports.cleaner.clean(project_id, [_SAMPLE])
        except Exception as error:
            # Only the type, because its words could quote a text.
            log.warning("The clean-up of personal data does not work: %s", type(error).__name__)
            return False
        return "ada.sample@example.com" not in cleaned.texts[0]

    def stop(self, project_id: str) -> None:
        with self._lock:
            if self._stop is not None:
                return
            self._stop = _Stop(project_id, self._ports.now())
        self._say("traces.capture_stopped", project_id, {})

    def try_again(self) -> None:
        stop = self._stop
        if stop is None or not self.cleaning_works(stop.project_id):
            return
        with self._lock:
            self._stop = None
        seconds = int((self._ports.now() - stop.at).total_seconds())
        self._say("traces.capture_resumed", stop.project_id, {"after_seconds": seconds})

    def _say(self, action: str, project_id: str, details: Mapping[str, int]) -> None:
        self._ports.security.audit.record(
            action, "project", project_id, details, project_id=project_id, actor=THE_APP
        )
        self._ports.publish(TOPIC_CAPTURE_CHANGED, {"project_id": project_id})


def choice_of(row: CaptureRow) -> CaptureChoice:
    return CaptureChoice(
        is_on=row.is_on,
        needs_yes=row.needs_yes,
        reason=row.reason,
        keep_days=row.keep_days,
        local_only=row.local_only,
    )
