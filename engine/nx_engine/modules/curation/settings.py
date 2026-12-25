"""What a user chose for one step of a project."""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from nx_engine.contracts.security import DetailValue, Security
from nx_engine.core import db, registry
from nx_engine.core.types import utc_now

from .models import SettingsRow


def load(project_id: str, step: str) -> dict[str, Any]:
    """The saved settings, or nothing when nobody changed them."""
    with db.read_session() as session:
        row = session.get(SettingsRow, (project_id, step))
    return dict(row.value) if row else {}


def save(
    session: Session,
    project_id: str,
    step: str,
    value: dict[str, Any],
    details: dict[str, DetailValue],
) -> None:
    """Save settings and note the change. `details` go to the activity log."""
    now = utc_now()
    session.execute(
        insert(SettingsRow)
        .values(project_id=project_id, step=step, value=value, updated_at=now)
        .on_conflict_do_update(
            index_elements=["project_id", "step"], set_={"value": value, "updated_at": now}
        )
    )
    registry.get(Security).audit.record(
        "curation.settings_changed",
        "project",
        project_id,
        {"step": step, **details},
        project_id=project_id,
        session=session,
    )
