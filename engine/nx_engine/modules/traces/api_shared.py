"""What the files with routes of this module share."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, cast

from nx_engine.contracts.traces import AgentTrace, ConsentBasis, Opinion, Origin, Traces
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.traces.service import TracesService

LOOK = {"x-right": "look"}
READ = {"x-right": "read_content"}
_SHORT = 200


def service() -> TracesService:
    return cast(TracesService, registry.get(Traces))


class TraceState(StrEnum):
    COMPLETE = "complete"
    CUT_OFF = "cut_off"
    FAILED = "failed"


class TraceSide(StrEnum):
    """What the conversation of a trace may be used for."""

    FREE = "free"
    TRAINING = "training"
    TESTING = "testing"
    KEPT_OUT = "kept_out"


class TraceSummary(ContractModel):
    id: str
    project_id: str
    agent_id: str
    at: UtcDatetime
    question: str
    """The start of it."""
    answer: str
    """The start of it. Empty when the model called a tool, or gave no answer."""
    state: TraceState
    origin: Origin
    consent: ConsentBasis
    keep_until: UtcDatetime
    is_text_only: bool
    case_id: str
    """The conversation, which is used once."""
    side: TraceSide
    opinion: Opinion | None
    """What the people who gave feedback think of the answer, or who decided about it."""


def shortened(text: str) -> str:
    text = " ".join(text[: _SHORT * 3].split())
    return text if len(text) <= _SHORT else f"{text[: _SHORT - 1]}…"


def summary_of(trace: AgentTrace) -> TraceSummary:
    return TraceSummary(**summary_values(trace))


def summary_values(trace: AgentTrace) -> dict[str, Any]:
    return {
        "id": trace.id,
        "project_id": trace.project_id,
        "agent_id": trace.agent_id,
        "at": trace.at,
        "question": shortened(trace.question),
        "answer": shortened(trace.answer_text),
        "state": TraceState(trace.state),
        "origin": trace.origin,
        "consent": trace.consent,
        "keep_until": trace.keep_until,
        "is_text_only": trace.is_text_only,
        "case_id": trace.conversation_id,
        "side": TraceSide(trace.side),
        "opinion": trace.opinion,
    }
