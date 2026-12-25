"""The guardrails in the database: the settings of each line, what the rules did, and the time
that they added. No text of a question or an answer comes here."""

from __future__ import annotations

import logging
import threading
from array import array
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy as sa

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import ServingError
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.conversion import Sessions
from nx_engine.modules.serving.guard.check import Note
from nx_engine.modules.serving.guard.rules import Guardrails
from nx_engine.modules.serving.models import GuardHitRow, GuardrailsRow, GuardTimeRow
from nx_engine.modules.serving.old import delete_old

log = logging.getLogger(__name__)

KEPT = timedelta(days=90)
"""As long as the figures of single requests (proposed)."""
MOST_WAITING = 20_000


class GuardrailsChangedError(ServingError):
    code = "serving.guardrails_changed"
    status = 409
    next_step = "Load the page again, and make your change once more."


@dataclass(frozen=True, slots=True)
class Saved:
    settings: Guardrails
    revision: int = 0
    """0 when nobody has set anything yet."""
    changed_at: datetime | None = None
    changed_by: str | None = None


@dataclass(frozen=True, slots=True)
class RuleCount:
    """What one rule did in a period. `count` is the number of requests."""

    rule_id: str
    rule_name: str
    direction: str
    action: str
    is_test: bool
    failed: bool
    count: int
    last_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class _Request:
    """Everything that is written for one request."""

    line_id: str
    version_id: str
    at: datetime
    request_id: str | None
    notes: Sequence[Note]
    first_ms: float | None
    total_ms: float | None


class SavedGuardrails:
    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        *,
        projects: Callable[[], Projects],
        security: Callable[[], Security],
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read_session = read_session
        self._projects = projects
        self._security = security
        self._clock = clock
        self._waiting: list[_Request] = []
        self._hand = threading.Lock()
        """Held for a moment, to put something into `_waiting` or to take all of it."""
        self._one_writer = threading.Lock()

    # --- the settings ---

    def all(self) -> dict[str, Saved | None]:
        """None when this version of the app cannot read the settings of a line."""
        found: dict[str, Saved | None] = {}
        with self._read_session() as session:
            for row in session.scalars(sa.select(GuardrailsRow)):
                try:
                    found[row.line_id] = _saved(row)
                except ValueError:
                    log.error("The guardrails of the line %s cannot be read.", row.line_id)
                    found[row.line_id] = None
        return found

    def save(self, line_id: str, settings: Guardrails, revision: int) -> Saved:
        """Raises GuardrailsChangedError when somebody else was faster."""
        project_id = self._projects().get_line(line_id).project_id
        security = self._security()
        who = security.identity.current()
        with self._session() as session:
            row = session.get(GuardrailsRow, line_id)
            if (row.revision if row else 0) != revision:
                raise GuardrailsChangedError("Somebody else has changed these guardrails.")
            before = _saved(row).settings if row else Guardrails()
            if row is None:
                row = GuardrailsRow(line_id=line_id)
                session.add(row)
            row.settings = settings.model_dump_json()
            row.revision = revision + 1
            row.changed_at = self._clock()
            row.changed_by = who.name
            security.audit.record(
                "serving.guardrails_changed",
                "model_line",
                line_id,
                {
                    "mode_before": before.mode.value,
                    "mode": settings.mode.value,
                    "when_check_fails": settings.when_check_fails.value,
                    "rules": "; ".join(
                        f"{rule.name}: {rule.action.value}{'' if rule.enabled else ' (off)'}"
                        for rule in settings.rules
                    ),
                },
                project_id=project_id,
                session=session,
            )
            return _saved(row)

    # --- what happened ---

    def add(
        self,
        line_id: str,
        version_id: str,
        request_id: str | None,
        notes: Sequence[Note],
        *,
        first_ms: float | None = None,
        total_ms: float | None = None,
    ) -> None:
        """Returns at once. `write` brings it to the disk."""
        request = _Request(
            line_id=line_id,
            version_id=version_id,
            at=self._clock(),
            request_id=request_id,
            notes=notes,
            first_ms=first_ms,
            total_ms=total_ms,
        )
        with self._hand:
            self._waiting.append(request)
            del self._waiting[:-MOST_WAITING]

    def write(self) -> None:
        """Everything that was added until now is in the database after this."""
        with self._one_writer:
            with self._hand:
                found, self._waiting = self._waiting, []
            if not found:
                return
            try:
                with self._session() as session:
                    session.add_all(row for request in found for row in _rows(request))
            except Exception:
                with self._hand:  # Nothing is lost: the next try takes them too.
                    self._waiting = [*found, *self._waiting][-MOST_WAITING:]
                raise

    def forget_before(self, moment: datetime) -> None:
        with self._read_session() as session:
            lines = session.scalars(sa.select(GuardHitRow.line_id).distinct()).all()
            versions = session.scalars(sa.select(GuardTimeRow.version_id).distinct()).all()
        delete_old(
            self._session,
            [
                sa.delete(GuardHitRow).where(
                    GuardHitRow.line_id == line_id, GuardHitRow.at < moment
                )
                for line_id in lines
            ]
            + [
                sa.delete(GuardTimeRow).where(
                    GuardTimeRow.version_id == version_id, GuardTimeRow.at < moment
                )
                for version_id in versions
            ],
        )

    def counts(self, line_id: str, since: datetime, until: datetime) -> list[RuleCount]:
        """For each rule and what it did, the number of requests. The most frequent first."""
        self.write()
        kind = (
            GuardHitRow.rule_id,
            GuardHitRow.direction,
            GuardHitRow.action,
            GuardHitRow.is_test,
            GuardHitRow.failed,
        )
        count = sa.func.count()
        query = (
            sa.select(*kind, sa.func.max(GuardHitRow.rule_name), count, sa.func.max(GuardHitRow.at))
            .where(GuardHitRow.line_id == line_id, GuardHitRow.at >= since, GuardHitRow.at < until)
            .group_by(*kind)
            .order_by(count.desc())
        )
        with self._read_session() as session:
            return [
                RuleCount(
                    rule_id=rule_id,
                    rule_name=name,
                    direction=direction,
                    action=action,
                    is_test=is_test,
                    failed=failed,
                    count=number,
                    last_at=last,
                )
                for rule_id, direction, action, is_test, failed, name, number, last in (
                    session.execute(query)
                )
            ]

    def latest(
        self, line_id: str, since: datetime, until: datetime, limit: int
    ) -> list[GuardHitRow]:
        self.write()
        query = (
            sa.select(GuardHitRow)
            .where(GuardHitRow.line_id == line_id, GuardHitRow.at >= since, GuardHitRow.at < until)
            .order_by(GuardHitRow.at.desc(), GuardHitRow.id.desc())
            .limit(limit)
        )
        with self._read_session() as session:
            return list(session.scalars(query))

    def times(
        self, version_id: str, since: datetime, until: datetime
    ) -> tuple[Sequence[float], Sequence[float]]:
        """The raw values: to the first word, and to the end."""
        self.write()
        first, total = array("d"), array("d")
        query = sa.select(GuardTimeRow.first_ms, GuardTimeRow.total_ms).where(
            GuardTimeRow.version_id == version_id,
            GuardTimeRow.at >= since,
            GuardTimeRow.at < until,
        )
        with self._read_session() as session:
            for first_ms, total_ms in session.execute(query):
                total.append(total_ms)
                if first_ms is not None:
                    first.append(first_ms)
        return first, total


def _saved(row: GuardrailsRow) -> Saved:
    return Saved(
        # A field that is not known here could be a rule of a newer app.
        settings=Guardrails.model_validate_json(row.settings, extra="forbid"),
        revision=row.revision,
        changed_at=row.changed_at,
        changed_by=row.changed_by,
    )


def _rows(request: _Request) -> list[GuardHitRow | GuardTimeRow]:
    rows: list[GuardHitRow | GuardTimeRow] = [
        GuardHitRow(
            line_id=request.line_id,
            at=request.at,
            id=new_id(),
            version_id=request.version_id,
            request_id=request.request_id,
            rule_id=note.rule_id,
            rule_name=note.rule_name,
            direction=note.direction.value,
            action=note.action.value,
            count=note.count,
            is_test=note.is_test,
            failed=note.failed,
        )
        for note in request.notes
    ]
    if request.total_ms is not None:
        rows.append(
            GuardTimeRow(
                version_id=request.version_id,
                at=request.at,
                id=new_id(),
                first_ms=request.first_ms,
                total_ms=request.total_ms,
            )
        )
    return rows
