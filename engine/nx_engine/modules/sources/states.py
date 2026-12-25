"""When a text may be used, and when a person has to look at it first (SRC-9, SRC-10)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.models import DocumentRow, ProjectRow, VersionRow

DEFAULT_CONFIDENCE_LIMIT = 0.8
"""(proposed)"""
BY_PERSON = "by_person"
"""A person left the document out."""
LOW_CONFIDENCE = "low_confidence"
NO_CONFIDENCE = "no_confidence"
CORRECTIONS = "corrections_to_check"
SENT_BACK = "sent_back"
"""A person found a mistake in a text that was in use."""
HELD_BACK = "held_back"

type Doubt = Mapping[str, Any]
"""``code``, ``message`` and ``next_step``."""


def confidence_limit(session: Session, project_id: str) -> float:
    row = session.get(ProjectRow, project_id)
    return row.confidence_limit if row is not None else DEFAULT_CONFIDENCE_LIMIT


def doubt_about(version: VersionRow, limit: float) -> Doubt | None:
    """Why a person has to look at a text that was read without a problem."""
    if version.doubt is not None:
        return {
            "code": SENT_BACK,
            "message": f"Sent back by a person: {version.doubt}",
            "next_step": "Compare the text with the page, then accept or correct it.",
        }
    if version.checked_at is not None:
        return None
    if version.corrections_from is not None:
        return {
            "code": CORRECTIONS,
            "message": "A person corrected this document before, and those corrections are not in "
            "this text.",
            "next_step": "Compare them with the new text. Then correct it again, or accept it.",
        }
    if version.confidence is None:
        return {
            "code": NO_CONFIDENCE,
            "message": "The parser did not say how sure it is about this text.",
            "next_step": "Compare the text with the page, then accept or correct it.",
        }
    if version.confidence < limit:
        return {
            "code": LOW_CONFIDENCE,
            "message": f"The text was read with a confidence of {version.confidence:.2f}. "
            f"The limit is {limit:.2f}.",
            "next_step": "Compare the text with the page, then accept or correct it.",
        }
    return None


def settle(row: DocumentRow, version: VersionRow, doubt: Doubt | None, now: datetime) -> None:
    """Gives a document the state of its text. Nothing else makes a document ready."""
    if row.is_held:
        keep_waiting(row, now)
        return
    row.state = DocumentState.NEEDS_REVIEW if doubt else DocumentState.READY
    row.state_code = str(doubt["code"]) if doubt else None
    row.state_reason = str(doubt["message"]) if doubt else None
    row.state_next_step = str(doubt["next_step"]) if doubt else None
    row.changed_at = now
    if doubt is None and version.ready_at is None:
        version.ready_at = now


def settle_again(session: Session, row: DocumentRow, now: datetime) -> None:
    """A version that was ready once needs no reading. Any other still has to be read."""
    version = session.get(VersionRow, (row.id, row.version))
    if row.is_held:
        keep_waiting(row, now)
    elif version is None or version.ready_at is None:
        wait_for(row, DocumentState.STORED, now)
    else:
        settle(row, version, doubt_about(version, confidence_limit(session, row.project_id)), now)


def wait_for(row: DocumentRow, state: DocumentState, now: datetime) -> None:
    row.state = state
    row.state_code = row.state_reason = row.state_next_step = None
    row.changed_at = now


def keep_waiting(row: DocumentRow, now: datetime, reason: str | None = None) -> None:
    """Only a person can take a document out of this state, or the source itself."""
    row.state = DocumentState.HELD
    row.state_code = HELD_BACK
    row.state_reason = reason or "This document is unusual for its source, so it is held back."
    row.state_next_step = "Open “Held back”, look at the document, and release or reject it."
    row.changed_at = now
