"""What a message can be about, in words of this app only.

No text of a document, a prompt, an answer or an error ever gets in here. Each sentence stands in this file, and
only the names of the project and the model line, numbers, and times are added. So a new kind of alert or job
gets a general sentence until somebody writes one for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from nx_engine.contracts.monitoring import AlertKind
from nx_engine.contracts.registry import GateKind


class About(StrEnum):
    """The four reasons for a message (WS-7)."""

    APPROVAL = "approval"
    FAILURE = "failure"
    DRIFT = "drift"
    BUDGET = "budget"


@dataclass(frozen=True, slots=True)
class Sentence:
    title: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Happening:
    """One thing that needs a person."""

    key: str
    """Always the same for the same thing, so that nobody hears of it twice."""
    about: About
    title: str
    reason: str
    path: str
    """The screen in the app that shows it."""
    at: datetime
    project_id: str | None = None
    line_id: str | None = None


APPROVALS = {
    GateKind.SOURCE: "A new source of documents waits for a decision",
    GateKind.TEACHER: "The use of a model for training data waits for a decision",
    GateKind.DATASET: "A dataset version waits for a decision",
    GateKind.PROMOTION: "A model version waits for a decision before it goes live",
    GateKind.ROUTING: "New rules for the routing of requests wait for a decision",
    GateKind.REFRESH: "The rebuild of a model waits for a decision",
}
APPROVAL_REASON = "The step stands still until somebody with the right to approve decides."
TERMS_CHANGED = Sentence(
    "The terms of a model changed", "Somebody has to decide whether the work with it goes on."
)
NEW_BASE_MODELS = Sentence(
    "There are new base models to test",
    "The app asks before it tests them, because a test can cost money.",
)
GRADER_DOUBTED = Sentence(
    "Somebody says that a grader is wrong",
    "A person who may set the rules has to say who is right.",
)

_DRIFT = {
    AlertKind.WORSE: Sentence(
        "A live model does worse in its tests",
        "It is below a limit of its rules, or clearly worse than at its release.",
    ),
    AlertKind.INPUTS_CHANGED: Sentence(
        "People ask a live model something else than before",
        "This alone does not say that the answers got worse.",
    ),
    AlertKind.QUALITY_FELL: Sentence(
        "The answers of a live model got worse",
        "Fewer answers to real users are as good as those of the reference.",
    ),
}
_ALERTS: dict[str, Sentence] = {
    AlertKind.NOT_RUN: Sentence(
        "The check of a live model did not run", "So nobody knows whether it still does well."
    ),
    AlertKind.MAY_NOT_SERVE: Sentence(
        "A live model may not answer real users", "Or it may soon not do so any more."
    ),
    AlertKind.BROKEN_LINKS: Sentence(
        "The trace from models to documents has holes",
        "The evidence for some versions is not complete.",
    ),
    AlertKind.INPUTS_NOT_READ: Sentence(
        "The requests to a live model could not be read", "So nobody knows whether they changed."
    ),
    AlertKind.QUALITY_NOT_SCORED: Sentence(
        "The answers of a live model could not be scored",
        "So nobody knows whether they are still good.",
    ),
    AlertKind.STEPPED_BACK: Sentence(
        "A live model clearly failed",
        "The app stepped back to what worked before, or could not do so.",
    ),
    AlertKind.FAILURES_NOT_SEEN: Sentence(
        "Nobody can see whether the live models fail",
        "Until this is repaired, the app does not step back by itself.",
    ),
    AlertKind.REFRESH_FAILED: Sentence(
        "The refresh of a model gave no better version",
        "It failed, or its new version did worse in the tests. The live version stays.",
    ),
    AlertKind.REMOVAL_WAITS: Sentence(
        "The removal of a document or a person waits for somebody",
        "It cannot go on alone, or the time of an accepted risk is over.",
    ),
}
_ANY_ALERT = Sentence("A live model needs attention", "The page behind the link says why.")


def alert(kind: str) -> tuple[About, Sentence]:
    """A model that got worse is drift. A check that did not run, or a model that broke, is a failure."""
    known = AlertKind(kind) if kind in AlertKind else None
    if known in _DRIFT:
        return About.DRIFT, _DRIFT[known]
    return About.FAILURE, _ALERTS.get(known, _ANY_ALERT) if known else _ANY_ALERT


_JOBS = {
    "catalogue": "Loading a model failed",
    "compute": "Work on a GPU failed",
    "curation": "Preparing documents failed",
    "datasets": "Work on a dataset failed",
    "distill": "Work of a teacher model failed",
    "evaluation": "A test failed to run",
    "fit": "A fit check failed",
    "monitoring": "A live check failed to run",
    "registry": "Work on a model version failed",
    "serving": "A model could not be brought into service",
    "sources": "Reading documents failed",
    "training": "A training run failed",
}
_ANY_JOB = "A job failed"
# Only errors of the core, whose meaning is fixed. A reason in words may repeat the name of a file.
_WHY = {
    "core.disk_full": "The disk is full.",
    "core.job_interrupted": "The app or the computer stopped while it ran.",
    "core.job_too_long": "It took longer than it may.",
    "core.job_silent": "It gave no sign of life any more.",
    "core.job_crashed": "The program behind it stopped without a reason.",
}
_NO_REASON = "The page behind the link says why."


def job(kind: str, code: str | None) -> Sentence:
    return Sentence(_JOBS.get(kind.split(".")[0], _ANY_JOB), _WHY.get(code or "", _NO_REASON))


def budget(percent: int) -> Sentence:
    if percent >= 100:
        return Sentence("A budget is used up", "Paid work stops until the budget is raised.")
    return Sentence(f"{percent}% of a budget is used", "At 100%, paid work stops.")


_EXPENSIVE = {
    "share": Sentence(
        "More requests than usual go to the expensive models",
        "This costs more. It can be a new task, or requests that are written to end up there.",
    ),
    "passage": Sentence(
        "Many requests to the expensive models repeat the same passage",
        "Somebody may add it so that their requests always go there, which costs more.",
    ),
}


def expensive(kind: str) -> Sentence:
    """The router watches how many requests go to the expensive models (RTR-17)."""
    return _EXPENSIVE.get(kind, _EXPENSIVE["share"])


_STOPPED_MOVES = {
    "held": "A move of requests to another model was stopped",
    "taken_back": "A move of requests to another model was taken back",
}


def stopped_move(state: str) -> Sentence:
    """The app did it by itself, because the new model passed a limit (RTR-13)."""
    title = _STOPPED_MOVES.get(state, _STOPPED_MOVES["held"])
    return Sentence(title, "The new model passed a limit. Look at what the app did.")


_NO_SERVER = {
    "no_gpu": "No GPU is free.",
    "at_most": "The largest number of servers is reached.",
    "budget": "The budget is reached.",
    "failed": "A server did not start.",
}


def no_more_servers(blocked_by: str) -> Sentence:
    why = _NO_SERVER.get(blocked_by, "")
    waits = "Questions wait longer than they should, or go to another model."
    return Sentence("A live model needs one more server", f"{why} {waits}".strip())
