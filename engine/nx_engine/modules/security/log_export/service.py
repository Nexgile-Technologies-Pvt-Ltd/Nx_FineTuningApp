"""Where the activity log goes, and the thread that sends it.

The log itself is the waiting line. It has every entry in order, so a target only needs the number of the last
entry that arrived there. Nothing else is stored while a SIEM is down.

What can end the wait is the clean-up of old entries (E20.13). It asks `safe_to_remove`, which keeps back what
a SIEM does not have yet, but only up to a limit. An alert goes out before that.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets as random
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit

import sqlalchemy as sa

from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditEntry,
    AuditResult,
    EgressPurpose,
    Secret,
    SecretNotFoundError,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.addresses import read_url
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.log_export.formats import Shorten, short_form
from nx_engine.modules.security.log_export.ways import (
    Kind,
    NotArrivedError,
    TargetSettings,
    Ways,
    checked,
)
from nx_engine.modules.security.models import AuditRow, LogTargetRow, Sessions, SettingRow
from nx_engine.modules.security.secret_store.service import SecretService

_log = logging.getLogger(__name__)

GROUP: Final = 500
"""Entries in one group (proposed)."""
FIRST_WAIT: Final = timedelta(seconds=5)
LONGEST_WAIT: Final = timedelta(minutes=5)
"""Between two tries while a SIEM is down (proposed). The wait doubles from the first to the longest."""
LIMIT_MB: Final = 1_000
"""How much of the log may wait for a SIEM before the clean-up goes on without it (proposed). That is about
1.5 million entries."""
WARN_AT: Final = 0.8
_LIMIT: Final = "log_export.limit_mb"
_SHORT_KEY: Final = "log_export.short_form_key"
_BESIDE_DETAILS: Final = 500
"""Bytes that an entry takes besides its details, about."""


class TargetNotFoundError(SecurityError):
    code = "security.log_target_not_found"
    next_step = "Load the page again. Somebody else may have removed it."


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    id: str
    name: str
    kind: Kind
    settings: TargetSettings
    is_on: bool
    added_at: datetime
    last_number: int
    last_sent_at: datetime | None
    failing_since: datetime | None
    problem: str | None
    next_step: str | None
    limit_warned: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Waiting:
    entries: int
    size_mb: float
    oldest_at: datetime | None


@dataclass(slots=True)
class _Pause:
    until: datetime
    wait: timedelta


class LogExport:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        alerts: Alerts,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._alerts = alerts
        self._now = now
        self._ways = Ways(egress)
        self._sending = threading.Lock()
        self._pauses: dict[str, _Pause] = {}
        self.wake: Callable[[], None] = lambda: None
        """Called when there is something to send at once."""

    # -- read ----------------------------------------------------------------------- #

    def all(self) -> Sequence[Target]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(LogTargetRow).order_by(LogTargetRow.added_at))
            return [_target(row) for row in rows]

    def get(self, target_id: str) -> Target:
        with self._sessions.read_session() as session:
            if row := session.get(LogTargetRow, target_id):
                return _target(row)
        raise TargetNotFoundError("The log does not go there any more.")

    def waiting(self, target: Target) -> Waiting:
        """What the SIEM does not have yet."""
        size = sa.func.coalesce(sa.func.sum(sa.func.length(AuditRow.details)), 0)
        with self._sessions.read_session() as session:
            count, details, oldest = session.execute(
                sa.select(sa.func.count(), size, sa.func.min(AuditRow.at)).where(
                    AuditRow.number > target.last_number
                )
            ).one()
        return Waiting(
            entries=count,
            size_mb=round((int(details) + count * _BESIDE_DETAILS) / 1_000_000, 1),
            oldest_at=oldest,
        )

    @property
    def limit_mb(self) -> int:
        return int(self._setting(_LIMIT) or LIMIT_MB)

    def safe_to_remove(self) -> int | None:
        """The clean-up may remove entries up to this number. None: no SIEM waits for any."""
        limit, numbers = self.limit_mb, list[int]()
        for target in self.all():
            if target.is_on and self.waiting(target).size_mb < limit:
                numbers.append(target.last_number)
        return min(numbers) if numbers else None

    # -- change ----------------------------------------------------------------------- #

    def add(
        self,
        *,
        name: str,
        kind: Kind,
        settings: TargetSettings,
        token: str | None,
        from_start: bool,
    ) -> Target:
        """Allow the address, and see whether a first entry arrives. So a wrong address or token shows at
        once, and not when somebody looks for an entry that never came."""
        who.not_in_an_emergency()
        settings = checked(kind, settings)
        target_id, details = new_id(), _details(name, kind, settings)
        if token:
            self._secrets.put(_secret(target_id), token, label=f"Token of “{name}”")
        try:
            self._allow(settings, name)
            entry = self._audit.record(
                "security.log_target_added", "log_target", target_id, details,
                category=AuditCategory.SECURITY, result=AuditResult.STARTED,
            )  # fmt: skip
            self._send(target_id, kind, settings, [entry])
        except Exception as error:
            code = getattr(error, "code", type(error).__name__)
            self._audit.record(
                "security.log_target_added", "log_target", target_id, {"reason_code": code},
                category=AuditCategory.SECURITY, result=AuditResult.FAILED,
            )  # fmt: skip
            self._secrets.delete(_secret(target_id))
            self._take_back_places()
            raise
        now = self._now()
        with self._sessions.session() as session:
            self._audit.record(
                "security.log_target_added", "log_target", target_id, details,
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.add(
                LogTargetRow(
                    id=target_id, name=name, kind=kind, settings=json.dumps(asdict(settings)),
                    is_on=True, added_at=now, last_number=0 if from_start else entry.number,
                    last_sent_at=now, limit_warned=False,
                )
            )  # fmt: skip
        self.wake()
        return self.get(target_id)

    def change(
        self,
        target_id: str,
        *,
        name: str,
        settings: TargetSettings,
        token: str | None,
        is_on: bool,
    ) -> Target:
        """No token: the one from before stays. Whoever switches a target on again gets everything that
        happened meanwhile."""
        who.not_in_an_emergency()
        before = self.get(target_id)
        settings = checked(before.kind, settings)
        if token:
            self._secrets.put(_secret(target_id), token, label=f"Token of “{name}”")
        if is_on:
            self._allow(settings, name)
        with self._sessions.session() as session:
            self._audit.record(
                "security.log_target_changed", "log_target", target_id,
                {**_details(name, before.kind, settings), "is_on": is_on},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(
                sa.update(LogTargetRow)
                .where(LogTargetRow.id == target_id)
                .values(
                    name=name, settings=json.dumps(asdict(settings)), is_on=is_on,
                    failing_since=None, problem=None, next_step=None,
                )
            )  # fmt: skip
        self._pauses.pop(target_id, None)
        self._take_back_places()
        self.wake()
        return self.get(target_id)

    def remove(self, target_id: str) -> None:
        who.not_in_an_emergency()
        target = self.get(target_id)
        with self._sessions.session() as session:
            self._audit.record(
                "security.log_target_removed", "log_target", target_id,
                _details(target.name, target.kind, target.settings),
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(sa.delete(LogTargetRow).where(LogTargetRow.id == target_id))
        self._secrets.delete(_secret(target_id))
        self._pauses.pop(target_id, None)
        self._take_back_places()

    def set_limit(self, limit_mb: int) -> None:
        who.not_in_an_emergency()
        with self._sessions.session() as session:
            self._audit.record(
                "security.log_export_limit_changed", "log_export", "log_export",
                {"limit_mb": limit_mb}, category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.merge(SettingRow(name=_LIMIT, value=str(limit_mb)))

    def try_now(self, target_id: str) -> Target:
        """Send what waits, without the pause after the last failure."""
        self.get(target_id)
        self._pauses.pop(target_id, None)
        self._send_waiting(target_id)
        return self.get(target_id)

    # -- send ------------------------------------------------------------------------- #

    def send_all(self) -> bool:
        """One round of the thread. A SIEM that is down has a pause, and the others go on. Returns whether
        there is a target at all."""
        targets = self.all()
        for target in targets:
            pause = self._pauses.get(target.id)
            if target.is_on and not (pause and self._now() < pause.until):
                self._send_waiting(target.id)
        return any(it.is_on for it in targets)

    def _send_waiting(self, target_id: str) -> None:
        with self._sending:
            while True:
                try:
                    target = self.get(target_id)
                except TargetNotFoundError:
                    return  # an admin has just removed it
                entries = self._next(target.last_number) if target.is_on else []
                if not entries:
                    return
                try:
                    count = self._send(target.id, target.kind, target.settings, entries)
                except Exception as error:
                    self._failed(target, error)
                    return
                self._arrived(target, first=entries[0].number, last=entries[count - 1].number)

    def _next(self, after: int) -> list[AuditEntry]:
        return self._audit.after(after, limit=GROUP)

    def _send(
        self, target_id: str, kind: Kind, settings: TargetSettings, entries: Sequence[AuditEntry]
    ) -> int:
        try:
            token: Secret | None = self._secrets.get(_secret(target_id))
        except SecretNotFoundError:
            token = None
        return self._ways.send(
            kind, settings, token, entries,
            channel=str(target_id), shorten=self._shorten() if settings.short_names else None,
        )  # fmt: skip

    def _arrived(self, target: Target, *, first: int, last: int) -> None:
        self._pauses.pop(target.id, None)
        with self._sessions.session() as session:
            session.execute(
                sa.update(LogTargetRow)
                .where(LogTargetRow.id == target.id)
                .values(
                    last_number=last, last_sent_at=self._now(), failing_since=None, problem=None,
                    next_step=None, limit_warned=False,
                )
            )  # fmt: skip
            if target.failing_since:
                self._audit.record(
                    "security.log_export_works_again", "log_target", target.id,
                    {"since": target.failing_since.isoformat(timespec="seconds")},
                    category=AuditCategory.SYSTEM, actor=THE_APP, session=session,
                )  # fmt: skip
            if target.last_number and first > target.last_number + 1:
                # The clean-up removed entries that this SIEM never got. It hears of it in the same stream.
                self._audit.record(
                    "security.log_export_gap", "log_target", target.id,
                    {"first_missing": target.last_number + 1, "last_missing": first - 1},
                    category=AuditCategory.SYSTEM, result=AuditResult.FAILED, actor=THE_APP,
                    session=session,
                )  # fmt: skip

    def _failed(self, target: Target, error: Exception) -> None:
        if not isinstance(error, SecurityError):
            _log.exception("The activity log could not be sent.")
        said = error if isinstance(error, SecurityError) else NotArrivedError(
            f"The app made a mistake ({type(error).__name__})."
        )  # fmt: skip
        before = self._pauses.get(target.id)
        wait = min(before.wait * 2, LONGEST_WAIT) if before else FIRST_WAIT
        self._pauses[target.id] = _Pause(self._now() + wait, wait)
        with self._sessions.session() as session:
            if target.failing_since is None:
                self._audit.record(
                    "security.log_export_stopped", "log_target", target.id,
                    {"reason_code": said.code, "last_sent_entry": target.last_number},
                    category=AuditCategory.SYSTEM, result=AuditResult.FAILED, actor=THE_APP,
                    session=session,
                )  # fmt: skip
            session.execute(
                sa.update(LogTargetRow)
                .where(LogTargetRow.id == target.id)
                .values(
                    failing_since=target.failing_since or self._now(), problem=said.detail,
                    next_step=said.next_step,
                )
            )  # fmt: skip
        self._look_at_limit(target)

    def _look_at_limit(self, target: Target) -> None:
        if target.limit_warned:
            return
        waiting, limit = self.waiting(target), self.limit_mb
        if waiting.size_mb < limit * WARN_AT:
            return
        with self._sessions.session() as session:
            self._audit.record(
                "security.log_export_limit_near", "log_target", target.id,
                {"waiting_entries": waiting.entries, "waiting_mb": round(waiting.size_mb),
                 "limit_mb": limit},
                category=AuditCategory.SYSTEM, result=AuditResult.FAILED, actor=THE_APP,
                session=session,
            )  # fmt: skip
            session.execute(
                sa.update(LogTargetRow)
                .where(LogTargetRow.id == target.id)
                .values(limit_warned=True)
            )
            self._alerts.add(
                session, "security.log_export_limit_near", target.id,
                f"The activity log does not reach “{target.name}”. {waiting.entries:,} entries wait, "
                f"about {waiting.size_mb:,.0f} MB. At {limit:,} MB the app stops keeping old entries "
                "back for it.",
            )  # fmt: skip
        self._alerts.wake()

    # -- parts ------------------------------------------------------------------------ #

    def _shorten(self) -> Shorten:
        kept = self._setting(_SHORT_KEY)
        if kept is None:
            kept = base64.b64encode(random.token_bytes(32)).decode()
            with self._sessions.session() as session:
                session.add(SettingRow(name=_SHORT_KEY, value=kept))
        return short_form(base64.b64decode(kept))

    def short_form_of(self, name: str) -> str:
        """For an admin who sees a short form in the SIEM and looks for the person."""
        return self._shorten()(name)

    def _setting(self, name: str) -> str | None:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, name)
            return row.value if row else None

    def _allow(self, settings: TargetSettings, name: str) -> None:
        host, port = _place(settings)
        for rule in self._egress.rules():
            if (rule.purpose, rule.host, rule.port) == (EgressPurpose.EXPORT, host, port) and (
                rule.internal or not settings.internal
            ):
                return
        self._egress.allow(
            host, port, EgressPurpose.EXPORT,
            internal=settings.internal, note=_note(name),
        )  # fmt: skip

    def _take_back_places(self) -> None:
        """Addresses that no target needs any more. Those that somebody allowed for another reason stay."""
        needed = {_place(it.settings) for it in self.all()}
        for rule in self._egress.rules():
            if (
                rule.purpose is EgressPurpose.EXPORT
                and not rule.managed
                and rule.note.startswith(_NOTE)
                and (rule.host, rule.port) not in needed
            ):
                self._egress.take_back(rule.id)


_NOTE: Final = "Activity log for "


def _note(name: str) -> str:
    return f"{_NOTE}“{name}”"


def _place(settings: TargetSettings) -> tuple[str, int]:
    target = read_url(settings.url)
    return target.host, target.port


def _secret(target_id: str) -> str:
    return f"security/{target_id}/log_token"


def _details(name: str, kind: Kind, settings: TargetSettings) -> dict[str, Any]:
    return {
        "name": name,
        "kind": kind,
        "host": urlsplit(settings.url).netloc,
        "short_names": settings.short_names,
    }


def _target(row: LogTargetRow) -> Target:
    kinds: dict[str, Kind] = {"splunk": "splunk", "web": "web", "syslog": "syslog"}
    return Target(
        id=row.id,
        name=row.name,
        kind=kinds[row.kind],
        settings=TargetSettings(**json.loads(row.settings)),
        is_on=row.is_on,
        added_at=row.added_at,
        last_number=row.last_number,
        last_sent_at=row.last_sent_at,
        failing_since=row.failing_since,
        problem=row.problem,
        next_step=row.next_step,
        limit_warned=row.limit_warned,
    )


__all__: Sequence[str] = ["LogExport", "Target", "TargetNotFoundError", "Waiting"]
