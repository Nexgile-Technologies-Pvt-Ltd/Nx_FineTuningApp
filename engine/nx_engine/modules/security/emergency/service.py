"""Emergency access (ADM-11): somebody has to act now, and nobody with the right role is there.

An admin makes codes beforehand and keeps them where people find them in an emergency, such as a safe. A code
works once, and there are two ways to use it:

- **Signed in.** The person stays who they are, and may do for an hour what a Builder and an Admin may do.
- **Not signed in**, because the login service does not work. Then nobody knows who it is, so this opens only
  what an Admin may do: enough to repair the login.

In both, nobody can approve, write the rules for a release or open the blind test set. Nobody can switch off
what watches over the emergency either. It ends by itself, everything is marked in the activity log, and an
alert goes out at the start and at the end.
"""

from __future__ import annotations

import logging
import secrets as random
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    AuditCategory,
    AuditEntry,
    AuditFilter,
    AuditResult,
    Right,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alert, Alerts
from nx_engine.modules.security.audit.service import EMERGENCY, AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.options import Options, digest
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, CustomRole, Grant
from nx_engine.modules.security.models import (
    AuditRow,
    EmergencyCodeRow,
    EmergencyUseRow,
    SessionRow,
    Sessions,
)

_log = logging.getLogger(__name__)

LASTS: Final = timedelta(minutes=60)
"""(proposed)"""
OFTEN: Final = 3
OFTEN_WITHIN: Final = timedelta(days=30)
"""(proposed) So many uses in this time are a sign that somebody needs a role, and not an emergency."""
SHOWN: Final = timedelta(days=365)
CODE_START: Final = "nxe-"
_LETTERS: Final = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
"""No letters that look like digits, because somebody may have to type it from paper."""

STARTED: Final = "security.emergency_started"
ENDED: Final = "security.emergency_ended"
REFUSED: Final = "security.emergency_code_refused"
REQUEST: Final = "security.emergency_request"

SIGNED_IN: Final = CustomRole(
    id="emergency",
    title="Emergency access",
    rights=frozenset({Right.LOOK, Right.READ_CONTENT, Right.REVIEW, Right.BUILD, Right.MANAGE}),
)
"""What an Admin and a Builder may do together. `APPROVE`, `SET_RULES` and `READ_BLIND_TEST` are missing on
purpose: an approval has to come from somebody who did not build."""
NOT_SIGNED_IN: Final = CustomRole(
    id="emergency-login",
    title="Emergency access without a sign-in",
    rights=frozenset({Right.LOOK, Right.MANAGE}),
)


class EmergencyCodeError(SecurityError):
    code = "security.emergency_code_not_valid"
    title = "This code does not work"
    next_step = "Check the code for a typing mistake. Each code works only once."


class EmergencyRunsError(SecurityError):
    code = "security.emergency_already_running"
    status = 409
    title = "Emergency access is running"
    next_step = "End it first. It also ends by itself."


class EmergencyNotFoundError(SecurityError):
    code = "security.emergency_not_found"
    next_step = "Load the page again."


class OwnReportError(SecurityError):
    code = "security.own_emergency_not_allowed"
    next_step = "Ask another admin to read this report."


@dataclass(frozen=True, slots=True, kw_only=True)
class Code:
    id: str
    place: str
    made_by: str
    made_at: datetime
    used_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Use:
    id: str
    place: str
    session_id: str
    person_id: str | None
    name: str
    why: str
    started_at: datetime
    ends_at: datetime
    ended_at: datetime | None
    ended_because: str | None
    checked_by: str | None
    checked_at: datetime | None

    @property
    def grants(self) -> Sequence[Grant]:
        return (Grant(SIGNED_IN if self.person_id else NOT_SIGNED_IN, EVERY_PROJECT),)

    @property
    def actor(self) -> Actor:
        """Of somebody who did not sign in. The name is only what they typed, and the log says so."""
        return Actor(
            kind=ActorKind.USER, name=f"{self.name} (not signed in, emergency access)", id=self.id
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Done:
    """How often something happened during the emergency."""

    action: str
    result: AuditResult
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Report:
    use: Use
    done: Sequence[Done]
    entries: Sequence[AuditEntry]
    """The newest ones."""
    alerts: Sequence[Alert]


class Emergency:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        options: Options,
        alerts: Alerts,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._options = options
        self._alerts = alerts
        self._now = now
        self._lock = threading.Lock()
        self._seen: dict[str, set[str]] = {}
        self._refused_at: datetime | None = None

    # -- codes -------------------------------------------------------------------------- #

    def codes(self) -> Sequence[Code]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(EmergencyCodeRow).order_by(EmergencyCodeRow.made_at))
            return [
                Code(
                    id=row.id, place=row.place, made_by=row.made_by, made_at=row.made_at,
                    used_at=row.used_at,
                )
                for row in rows
            ]  # fmt: skip

    def make_code(self, place: str) -> str:
        """The database keeps only a digest, so the code can be read this one time."""
        who.not_in_an_emergency()
        parts = ("".join(random.choice(_LETTERS) for _ in range(5)) for _ in range(5))
        code, code_id = CODE_START + "-".join(parts), new_id()
        with self._sessions.session() as session:
            self._audit.record(
                "security.emergency_code_made", "emergency_code", code_id, {"place": place},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.add(
                EmergencyCodeRow(
                    id=code_id, code_digest=_digest(code), place=place,
                    made_by=who.current().name, made_at=self._now(), used_at=None,
                )
            )  # fmt: skip
        return code

    def remove_code(self, code_id: str) -> None:
        who.not_in_an_emergency()
        with self._sessions.session() as session:
            row = session.get(EmergencyCodeRow, code_id)
            if row is None:
                raise EmergencyNotFoundError("This code does not exist any more.")
            self._audit.record(
                "security.emergency_code_removed", "emergency_code", code_id, {"place": row.place},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.delete(row)

    # -- begin ---------------------------------------------------------------------------- #

    def start(self, code: str, why: str) -> Use:
        """For somebody who is signed in."""
        caller = who.caller()
        if caller is None or caller.session_id is None:
            raise who.SignInNeededError("Everybody here works without signing in.")
        if caller.emergency:
            raise EmergencyRunsError("Your emergency access runs already.")
        try:
            with self._sessions.session() as session:
                use = self.take(
                    session, code, session_id=caller.session_id, person_id=caller.actor.id,
                    name=caller.actor.name, why=why,
                )  # fmt: skip
        except EmergencyCodeError:
            self.note_wrong_code()
            raise
        self.tell()
        return use

    def tell(self) -> None:
        """After the transaction of `take`: the alert goes out now."""
        self._alerts.wake()

    def take(
        self, session: Session, code: str, *, session_id: str, person_id: str | None, name: str,
        why: str,
    ) -> Use:  # fmt: skip
        """Use the code up and begin, in the transaction of the caller. Call `tell` after it, and
        `note_wrong_code` when this raises EmergencyCodeError."""
        now = self._now()
        place = session.scalar(
            sa.update(EmergencyCodeRow)
            .where(
                EmergencyCodeRow.code_digest == _digest(code), EmergencyCodeRow.used_at.is_(None)
            )
            .values(used_at=now)
            .returning(EmergencyCodeRow.place)
        )
        if place is None:
            raise EmergencyCodeError("There is no such code, or somebody has used it.")
        row = EmergencyUseRow(
            id=new_id(), place=place, session_id=session_id, person_id=person_id, name=name,
            why=why, started_at=now, ends_at=now + LASTS,
        )  # fmt: skip
        session.add(row)
        session.flush()
        use, times = _use(row), self._times(session, now)
        self._audit.record(
            STARTED, "emergency_access", use.id,
            {
                EMERGENCY: use.id, "why": why, "place": place, "signed_in": person_id is not None,
                "ends_at": use.ends_at.isoformat(timespec="seconds"), "times_in_30_days": times,
            },
            category=AuditCategory.SECURITY, session=session,
            actor=use.actor if person_id is None else None,
        )  # fmt: skip
        self._alerts.add(session, STARTED, use.id, self._begins(use, times))
        return use

    def _begins(self, use: Use, times: int) -> str:
        known = (
            "" if use.person_id else " They did not sign in, so the name is only what they typed."
        )
        again = f" This is number {times} in 30 days." if times > 1 else ""
        return (
            f"Emergency access began on {self._options.address() or 'the team server'}: {use.name}. "
            f"Reason: {use.why}. The code was from “{use.place}”. It ends at "
            f"{use.ends_at.astimezone(UTC):%H:%M} UTC.{known}{again}"
        )

    def note_wrong_code(self) -> None:
        """Once a minute at most, so that nobody can fill the log from outside. A code has 125 random
        bits, so trying them out leads nowhere."""
        now = self._now()
        with self._lock:
            if self._refused_at and timedelta() <= now - self._refused_at < timedelta(minutes=1):
                return
            self._refused_at = now
        self._audit.record(
            REFUSED, "emergency_access", "emergency_access",
            category=AuditCategory.SECURITY, result=AuditResult.REFUSED,
            actor=None if who.caller() else THE_APP,
        )  # fmt: skip

    # -- while it runs ------------------------------------------------------------------------ #

    def running(self, session_id: str) -> Use | None:
        """Asked at each request, so it is over at the second when it ends."""
        with self._sessions.read_session() as session:
            row = session.scalar(
                sa.select(EmergencyUseRow).where(
                    EmergencyUseRow.session_id == session_id,
                    EmergencyUseRow.ended_at.is_(None),
                    EmergencyUseRow.ends_at > self._now(),
                )
            )
            return _use(row) if row else None

    def note_request(self, method: str, path: str) -> None:
        """Call it as the person. Every change, and everything they look at once. So the report does not
        depend on what each module writes down."""
        caller = who.caller()
        if caller is None or caller.emergency is None:
            return
        what = f"{method} {path}"[:290]
        if method not in ("GET", "HEAD"):
            self._audit.record(REQUEST, "route", what, category=AuditCategory.SECURITY)
            return
        with self._lock:
            seen = self._seen.setdefault(caller.emergency, set())
            if what in seen:
                return
            seen.add(what)
        self._audit.record_read("route", what, action=REQUEST)

    # -- the end ------------------------------------------------------------------------------- #

    def end_mine(self) -> None:
        caller = who.caller()
        if caller is None or caller.emergency is None:
            raise EmergencyNotFoundError("You have no emergency access now.")
        self._end(self.get(caller.emergency), "person")

    def end(self, use_id: str) -> None:
        """For an admin who does not want it to go on."""
        who.not_in_an_emergency()
        use = self.get(use_id)
        if use.ended_at is None:
            self._end(use, "admin")

    def end_due(self) -> bool:
        """One round of the thread. Returns whether one still runs."""
        now = self._now()
        with self._sessions.read_session() as session:
            rows = session.execute(
                sa.select(EmergencyUseRow, SessionRow.id)
                .outerjoin(SessionRow, SessionRow.id == EmergencyUseRow.session_id)
                .where(EmergencyUseRow.ended_at.is_(None))
            )
            open_ones = [(_use(row), is_open is not None) for row, is_open in rows]
        still = 0
        for use, is_open in open_ones:
            if now >= use.ends_at:
                self._end(use, "time")
            elif not is_open:
                self._end(use, "signed_out")
            else:
                still += 1
        return still > 0

    def _end(self, use: Use, because: str) -> None:
        now = self._now()
        with self._sessions.session() as session:
            ended = session.execute(
                sa.update(EmergencyUseRow)
                .where(EmergencyUseRow.id == use.id, EmergencyUseRow.ended_at.is_(None))
                .values(ended_at=min(now, use.ends_at), ended_because=because)
                .returning(EmergencyUseRow.id)
            ).all()
            if not ended:
                return  # somebody else was faster
            if use.person_id is None:
                session.execute(sa.delete(SessionRow).where(SessionRow.id == use.session_id))
            self._audit.record(
                ENDED, "emergency_access", use.id, {EMERGENCY: use.id, "because": because},
                category=AuditCategory.SECURITY, session=session,
                actor=THE_APP if because in ("time", "signed_out") else None,
            )  # fmt: skip
            self._alerts.add(
                session, ENDED, use.id,
                f"The emergency access of {use.name} has ended. Read the report under Security, "
                "“Emergency access”.",
            )  # fmt: skip
        with self._lock:
            self._seen.pop(use.id, None)
        self.tell()

    # -- afterwards -------------------------------------------------------------------------------- #

    def uses(self) -> Sequence[Use]:
        with self._sessions.read_session() as session:
            rows = session.scalars(
                sa.select(EmergencyUseRow)
                .where(EmergencyUseRow.started_at > self._now() - SHOWN)
                .order_by(EmergencyUseRow.started_at.desc())
            )
            return [_use(row) for row in rows]

    def get(self, use_id: str) -> Use:
        with self._sessions.read_session() as session:
            if row := session.get(EmergencyUseRow, use_id):
                return _use(row)
        raise EmergencyNotFoundError("There was no such emergency access.")

    def times_lately(self) -> int:
        with self._sessions.read_session() as session:
            return self._times(session, self._now())

    def _times(self, session: Session, now: datetime) -> int:
        return session.scalar(
            sa.select(sa.func.count())
            .select_from(EmergencyUseRow)
            .where(EmergencyUseRow.started_at > now - OFTEN_WITHIN)
        ) or 0  # fmt: skip

    def report(self, use_id: str) -> Report:
        """What happened, from the activity log. A job that began in the emergency and goes on is in it
        too."""
        use = self.get(use_id)
        since = use.started_at - timedelta(minutes=1)
        with self._sessions.read_session() as session:
            rows = session.execute(
                sa.select(AuditRow.action, AuditRow.result, sa.func.count())
                .where(AuditRow.at >= since, AuditRow.details.contains(use.id, autoescape=True))
                .group_by(AuditRow.action, AuditRow.result)
                .order_by(AuditRow.action, AuditRow.result)
            )
            done = [
                Done(action=action, result=AuditResult(result), count=count)
                for action, result, count in rows
            ]
        wanted = AuditFilter(text=use.id, since=since)
        entries = self._audit.search(wanted, limit=200).entries
        return Report(use=use, done=done, entries=entries, alerts=self._alerts.about(use.id))

    def note_checked(self, use_id: str) -> None:
        """An admin has read the report. Not the person whom it is about."""
        who.not_in_an_emergency()
        use, me = self.get(use_id), who.current()
        if use.ended_at is None:
            raise EmergencyRunsError("The report is finished when the emergency access has ended.")
        if use.person_id == me.id:
            raise OwnReportError("This report is about you, so another admin has to read it.")
        with self._sessions.session() as session:
            self._audit.record(
                "security.emergency_report_read", "emergency_access", use_id,
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(
                sa.update(EmergencyUseRow)
                .where(EmergencyUseRow.id == use_id)
                .values(checked_by=me.name, checked_at=self._now())
            )


def _digest(code: str) -> str:
    """However somebody types it: small letters, spaces, with or without the lines."""
    return digest("".join(it for it in code.upper() if it.isalnum())[-25:])


def _use(row: EmergencyUseRow) -> Use:
    return Use(
        id=row.id,
        place=row.place,
        session_id=row.session_id,
        person_id=row.person_id,
        name=row.name,
        why=row.why,
        started_at=row.started_at,
        ends_at=row.ends_at,
        ended_at=row.ended_at,
        ended_because=row.ended_because,
        checked_by=row.checked_by,
        checked_at=row.checked_at,
    )
