"""When a text may be used, and when a person has to look at it first (SRC-9)."""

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

type Doubt = Mapping[str, Any]
"""``code``, ``message`` and ``next_step``."""


def confidence_limit(session: Session, project_id: str) -> float:
    row = session.get(ProjectRow, project_id)
    return row.confidence_limit if row is not None else DEFAULT_CONFIDENCE_LIMIT


def doubt_about(version: VersionRow, limit: float) -> Doubt | None:
    """Why a person has to look at a text that was read without a problem."""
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
    """Gives a document the state of its text."""
    row.state = DocumentState.NEEDS_REVIEW if doubt else DocumentState.READY
    row.state_code = str(doubt["code"]) if doubt else None
    row.state_reason = str(doubt["message"]) if doubt else None
    row.state_next_step = str(doubt["next_step"]) if doubt else None
    row.changed_at = now
    if doubt is None and version.ready_at is None:
        version.ready_at = now
