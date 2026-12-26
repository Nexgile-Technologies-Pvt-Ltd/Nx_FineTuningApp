"""Turns events of the engine into things that need a person, and says later whether they still do."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Collection, Iterator
from datetime import datetime

from nx_engine.contracts.catalogue import TOPIC_RETEST, TOPIC_TERMS_CHANGED
from nx_engine.contracts.cost import BUDGET_ALERT
from nx_engine.contracts.monitoring import TOPIC_ALERT, Monitoring, WatchAlert
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import TOPIC_GATE_OPENED, Gate, Gates, GateState
from nx_engine.contracts.router import TOPIC_ROLLOUT_CHANGED, TOPIC_SHARE_ALERT
from nx_engine.contracts.serving import SCALING_TOPIC
from nx_engine.contracts.traces import TOPIC_GRADER_DOUBTED
from nx_engine.core import jobs, registry
from nx_engine.core.events import Event
from nx_engine.core.types import PageRequest
from nx_engine.modules.projects.messages import what
from nx_engine.modules.projects.messages.what import About, Happening

log = logging.getLogger(__name__)

JOBS = "jobs.changed"
_MOST_ALERTS = 500


def from_event(event: Event) -> Happening | None:
    """What this event means for a person, or None when it needs nobody."""
    try:
        return _READ[event.topic](event)
    except Exception as error:
        # The object can be gone by now. Its text could be anything, so only the kind of error is logged.
        log.warning("%s could not be read for a message (%s)", event.topic, type(error).__name__)
        return None


def missed(since: datetime) -> Iterator[Happening]:
    """What is still open, for when the events of a long time are gone.

    Budgets are not here: nobody keeps when a budget passed a limit. The next cost tells it again.
    """
    if _is_there("registry"):
        gates = registry.get(Gates).list_gates(states=[GateState.OPEN], limit=200)
        yield from (_gate(gate) for gate in gates.items if gate.opened_at >= since)
    failed = jobs.find(PageRequest(limit=200), states=[jobs.JobState.FAILED])
    yield from (_job(job) for job in failed.items if (job.finished_at or job.changed_at) >= since)
    if _is_there("monitoring"):
        alerts = registry.get(Monitoring).alerts(limit=_MOST_ALERTS)
        yield from (_alert(alert) for alert in alerts if alert.last_at >= since)


def still_needed(keys: Collection[str]) -> Callable[[str], bool]:
    """Whether a thing still needs a person. One question for each kind, however many there are.

    When a module does not answer, the thing counts as needed: one message too many is better than silence.
    """
    open_alerts: set[str] | None = None
    if any(key.startswith("alert:") for key in keys) and _is_there("monitoring"):
        try:
            found = registry.get(Monitoring).alerts(limit=_MOST_ALERTS)
            open_alerts = {alert.id for alert in found} if len(found) < _MOST_ALERTS else None
        except Exception as error:
            log.warning("The open alerts could not be read (%s)", type(error).__name__)

    def is_needed(key: str) -> bool:
        kind, _, rest = key.partition(":")
        item_id = rest.partition(":")[0]
        try:
            if kind == "gate":
                return registry.get(Gates).get_gate(item_id).state is GateState.OPEN
            if kind == "job":
                return jobs.get(item_id).state is jobs.JobState.FAILED
        except Exception as error:
            return "not_found" not in str(getattr(error, "code", ""))
        return kind != "alert" or open_alerts is None or item_id in open_alerts

    return is_needed


def _is_there(module: str) -> bool:
    return registry.current().source(module) == "real"


# --- One for each topic ------------------------------------------------------------------------------


def _from_gate(event: Event) -> Happening | None:
    gate = registry.get(Gates).get_gate(str(event.data["gate_id"]))
    return _gate(gate) if gate.state is GateState.OPEN else None


def _gate(gate: Gate) -> Happening:
    return Happening(
        key=f"gate:{gate.id}",
        about=About.APPROVAL,
        title=what.APPROVALS.get(gate.request.kind, "A step waits for a decision"),
        reason=what.APPROVAL_REASON,
        path=_with_project(f"/registry/gates/{gate.id}", gate.request.project_id),
        at=gate.opened_at,
        project_id=gate.request.project_id,
        line_id=gate.request.line_id,
    )


def _from_job(event: Event) -> Happening | None:
    # Nearly every event is about a job that goes well, so this comes before any question to the database.
    if event.data.get("state") != "failed":
        return None
    job = jobs.get(str(event.data["id"]))
    return _job(job) if job.state is jobs.JobState.FAILED else None


def _job(job: jobs.Job) -> Happening:
    sentence = what.job(job.kind, job.code)
    line_id = job.payload.get("line_id")
    return Happening(
        # A job that is started again and fails again is something new.
        key=f"job:{job.id}:{job.attempt}",
        about=About.FAILURE,
        title=sentence.title,
        reason=sentence.reason,
        path=_with_project(job.screen_path or "/", job.project_id),
        at=job.finished_at or job.changed_at,
        project_id=job.project_id,
        line_id=line_id if isinstance(line_id, str) else None,
    )


def _from_alert(event: Event) -> Happening | None:
    if event.data.get("state") != "open":
        return None
    found = registry.get(Monitoring).alerts(limit=_MOST_ALERTS)
    alert = next((one for one in found if one.id == event.data["alert_id"]), None)
    return _alert(alert) if alert else None


def _alert(alert: WatchAlert) -> Happening:
    about, sentence = what.alert(alert.kind)
    project_id = _project_of(alert.line_id)
    # The same alert speaks up again only when something new was found.
    found = hashlib.sha256("\n".join(sorted(it.key for it in alert.findings)).encode())
    path = f"/monitoring/lines/{alert.line_id}" if alert.line_id else "/monitoring"
    return Happening(
        key=f"alert:{alert.id}:{found.hexdigest()[:12]}",
        about=about,
        title=sentence.title,
        reason=sentence.reason,
        path=_with_project(path, project_id),
        at=alert.last_at,
        project_id=project_id,
        line_id=alert.line_id if project_id else None,
    )


def _from_budget(event: Event) -> Happening | None:
    budget_id, percent = str(event.data["budget_id"]), int(event.data["percent"])
    # Both are missing when the budget belongs to an agent, which can work for several projects.
    project_id, line_id = event.data.get("project_id"), event.data.get("line_id")
    sentence = what.budget(percent)
    return Happening(
        # The month is part of it, because most budgets begin again with each month.
        key=f"budget:{budget_id}:{percent}:{event.at:%Y-%m}",
        about=About.BUDGET,
        title=sentence.title,
        reason=sentence.reason,
        path=_with_project("/cost", project_id),
        at=event.at,
        project_id=project_id,
        line_id=line_id,
    )


def _from_router(event: Event) -> Happening | None:
    sentence = what.expensive(str(event.data["kind"]))
    return Happening(
        key=f"expensive:{event.data['alert_id']}",
        # Of the four things that a message can be about, it is money.
        about=About.BUDGET,
        title=sentence.title,
        reason=sentence.reason,
        path="/router/alerts",
        at=event.at,
    )


def _from_rollout(event: Event) -> Happening | None:
    state = event.data.get("alert")
    if not state:  # A person did it, or it went on as planned.
        return None
    sentence = what.stopped_move(str(state))
    return Happening(
        # One move can stop more than once.
        key=f"rollout:{event.data['rollout_id']}:{event.at:%Y-%m-%dT%H:%M}",
        about=About.FAILURE,
        title=sentence.title,
        reason=sentence.reason,
        path="/router/moves",
        at=event.at,
    )


def _from_scaling(event: Event) -> Happening | None:
    if event.data.get("state") != "blocked":
        return None
    project_id, line_id = str(event.data["project_id"]), str(event.data["line_id"])
    why = str(event.data["blocked_by"])
    sentence = what.no_more_servers(why)
    return Happening(
        key=f"scaling:{line_id}:{why}:{event.at:%Y-%m-%d}",
        about=About.BUDGET if why == "budget" else About.FAILURE,
        title=sentence.title,
        reason=sentence.reason,
        path=_with_project(f"/serving/live/{line_id}", project_id),
        at=event.at,
        project_id=project_id,
        line_id=line_id,
    )


def _from_terms(event: Event) -> Happening | None:
    # Without a project it is news for the page of the catalogue only. With `open` 0 all is decided.
    project_id = event.data.get("project_id")
    if not project_id or event.data.get("open") == 0:
        return None
    return Happening(
        key=f"terms:{event.data['change_id']}:{project_id}",
        about=About.APPROVAL,
        title=what.TERMS_CHANGED.title,
        reason=what.TERMS_CHANGED.reason,
        path=_with_project("/catalogue/changes", project_id),
        at=event.at,
        project_id=project_id,
    )


def _from_retest(event: Event) -> Happening | None:
    if event.data.get("state") != "asks":
        return None
    project_id, line_id = str(event.data["project_id"]), str(event.data["line_id"])
    return Happening(
        key=f"retest:{event.data['retest_id']}",
        about=About.APPROVAL,
        title=what.NEW_BASE_MODELS.title,
        reason=what.NEW_BASE_MODELS.reason,
        path=_with_project(f"/catalogue/retests/{line_id}", project_id),
        at=event.at,
        project_id=project_id,
        line_id=line_id,
    )


def _from_doubt(event: Event) -> Happening:
    project_id = str(event.data["project_id"])
    return Happening(
        # Each answer that somebody doubts gives an event.
        key=f"doubt:{project_id}:{event.at:%Y-%m-%d}",
        about=About.APPROVAL,
        title=what.GRADER_DOUBTED.title,
        reason=what.GRADER_DOUBTED.reason,
        path=_with_project("/traces/doubts", project_id),
        at=event.at,
        project_id=project_id,
    )


def _project_of(line_id: str | None) -> str | None:
    if line_id is None:
        return None
    try:
        return registry.get(Projects).get_line(line_id).project_id
    except ProjectsError:
        return None


def _with_project(path: str, project_id: str | None) -> str:
    """So that the app opens the right project first."""
    if project_id is None or "project=" in path:
        return path
    return f"{path}{'&' if '?' in path else '?'}project={project_id}"


_READ: dict[str, Callable[[Event], Happening | None]] = {
    TOPIC_GATE_OPENED: _from_gate,
    JOBS: _from_job,
    TOPIC_ALERT: _from_alert,
    BUDGET_ALERT: _from_budget,
    TOPIC_SHARE_ALERT: _from_router,
    TOPIC_ROLLOUT_CHANGED: _from_rollout,
    TOPIC_TERMS_CHANGED: _from_terms,
    TOPIC_RETEST: _from_retest,
    SCALING_TOPIC: _from_scaling,
    TOPIC_GRADER_DOUBTED: _from_doubt,
}
TOPICS = tuple(_READ)
