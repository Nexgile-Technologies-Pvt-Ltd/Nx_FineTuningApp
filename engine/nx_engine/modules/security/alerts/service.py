"""Alerts: emergency access began, or the activity log does not reach the SIEM.

There is one address for all of them, a web address of a chat (Slack, Mattermost and others take
`{"text": "…"}`). Each alert is written down first and sent by a thread, so nobody has to wait for it, and a
restart loses none. When it cannot be sent, the activity log says so and the app keeps trying for a day.

The app also publishes `security.alert`, so that the notifications of E04.6 (#50) can send it by email and to
Microsoft Teams.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from urllib.parse import urlsplit

import httpx
import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditResult,
    EgressPurpose,
    EgressRule,
    Secret,
    SecretNotFoundError,
    SecurityError,
)
from nx_engine.core import events
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.addresses import read_url
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import AlertRow, Sessions, SettingRow
from nx_engine.modules.security.secret_store.service import SecretService

_log = logging.getLogger(__name__)

TOPIC: Final = "security.alert"
"""Data: `alert_id`, `about` (the action in the activity log) and `object_id`."""
TIME_LIMIT: Final = 10.0
TRY_FOR: Final = timedelta(days=1)
"""(proposed) After that an alert is no news any more."""
WAITS: Final = (15, 60, 300, 900, 3600)
"""Seconds until the next try. The last one repeats (proposed)."""
SENT: Final = "security.alert_sent"
NOT_SENT: Final = "security.alert_not_sent"
_SECRET: Final = "security/alerts/address"
_PLACE: Final = "alerts.place"
_NOTE: Final = "Alerts of this app"


class AlertNotSentError(SecurityError):
    code = "security.alert_not_sent"
    status = 502
    title = "The alert did not arrive"
    next_step = "Check the address for alerts. The app tries again by itself."


class AlertAddressError(SecurityError):
    code = "security.alert_address_not_valid"
    status = 422
    title = "This cannot be used"
    next_step = "Enter the web address that your chat made for incoming messages."


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertPlace:
    """Where alerts go. The whole address is a secret, because whoever has it can write there."""

    host: str
    port: int
    internal: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Alert:
    id: str
    about: str
    object_id: str
    says: str
    made_at: datetime
    state: str
    """`waiting`, `sent`, `given_up` or `no_address`."""
    problem: str | None


class Alerts:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        secrets: SecretService,
        egress: EgressService,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._secrets = secrets
        self._egress = egress
        self._now = now
        self.wake: Callable[[], None] = lambda: None
        """Called when an alert waits."""
        self._kept: Secret | None = None

    # -- the address ------------------------------------------------------------------- #

    def place(self) -> AlertPlace | None:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, _PLACE)
            return AlertPlace(**json.loads(row.value)) if row else None

    def set_address(self, url: str, *, internal: bool) -> None:
        """Send a first message there, so that a wrong address shows at once."""
        who.not_in_an_emergency()
        url = url.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise AlertAddressError("This is not a web address.")
        target = read_url(url)
        place = AlertPlace(host=target.host, port=target.port, internal=internal)
        before = self.place()
        self._allow(place)
        try:
            self._post(url, "Alerts of the Nx FineTuningApp now come here.")
        except Exception:
            if before is None or (before.host, before.port) != (place.host, place.port):
                self._take_back(place)
            raise
        self._secrets.put(_SECRET, url, label="Address for alerts")
        with self._sessions.session() as session:
            self._audit.record(
                "security.alert_address_changed", "alert_address", "alert_address",
                {"host": place.host, "port": place.port},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            text = json.dumps({"host": place.host, "port": place.port, "internal": internal})
            session.merge(SettingRow(name=_PLACE, value=text))
        if before and (before.host, before.port) != (place.host, place.port):
            self._take_back(before)

    def remove_address(self) -> None:
        who.not_in_an_emergency()
        before = self.place()
        if before is None:
            return
        with self._sessions.session() as session:
            self._audit.record(
                "security.alert_address_removed", "alert_address", "alert_address",
                {"host": before.host}, category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            session.execute(sa.delete(SettingRow).where(SettingRow.name == _PLACE))
        self._secrets.delete(_SECRET)
        self._take_back(before)

    def keep_address(self, keep: bool) -> None:
        """Before the secrets of the server are locked. People have to hear of it, so this one address stays in
        memory until they are open again."""
        try:
            self._kept = self._secrets.get(_SECRET) if keep else None
        except SecurityError:
            self._kept = None

    # -- alerts ------------------------------------------------------------------------ #

    def add(self, session: Session, about: str, object_id: str, says: str) -> str:
        """It goes out as soon as the transaction is saved."""
        alert_id, now = new_id(), self._now()
        session.add(
            AlertRow(
                id=alert_id, about=about, object_id=object_id, says=says, made_at=now,
                state="waiting", tries=0, next_try_at=now,
            )
        )  # fmt: skip
        return alert_id

    def about(self, object_id: str) -> Sequence[Alert]:
        with self._sessions.read_session() as session:
            rows = session.scalars(
                sa.select(AlertRow)
                .where(AlertRow.object_id == object_id)
                .order_by(AlertRow.made_at, AlertRow.id)
            )
            return [_alert(row) for row in rows]

    def not_arrived(self) -> int:
        """How many could not be sent so far, of those that still matter."""
        with self._sessions.read_session() as session:
            return session.scalar(
                sa.select(sa.func.count()).select_from(AlertRow).where(
                    AlertRow.state != "sent", AlertRow.made_at > self._now() - TRY_FOR,
                    sa.or_(AlertRow.tries > 0, AlertRow.state == "no_address"),
                )
            ) or 0  # fmt: skip

    def send_due(self) -> bool:
        """One round of the thread. Returns whether an alert still waits."""
        with self._sessions.read_session() as session:
            rows = session.scalars(
                sa.select(AlertRow)
                .where(AlertRow.state == "waiting", AlertRow.next_try_at <= self._now())
                .order_by(AlertRow.made_at, AlertRow.id)
            )
            due = [
                (row.id, row.tries, row.made_at, row.about, row.object_id, row.says) for row in rows
            ]
        for alert_id, tries, made_at, about, object_id, says in due:
            if tries == 0:
                _publish(alert_id, about, object_id)
            self._send(alert_id, tries, made_at, about, says)
        with self._sessions.read_session() as session:
            waits = sa.select(AlertRow.id).where(AlertRow.state == "waiting").limit(1)
            return session.scalar(waits) is not None

    def _send(self, alert_id: str, tries: int, made_at: datetime, about: str, says: str) -> None:
        now, state, problem = self._now(), "sent", None
        code: str | None = None
        try:
            self._post((self._kept or self._secrets.get(_SECRET)).reveal(), says)
        except SecretNotFoundError:
            state, code = "no_address", "no_address"
            problem = "Nobody has entered an address for alerts."
        except SecurityError as error:
            state, code, problem = "waiting", error.code, error.detail
        except Exception as error:
            _log.exception("An alert could not be sent.")
            state, code, problem = "waiting", type(error).__name__, "The app made a mistake."
        if state == "waiting" and now - made_at >= TRY_FOR:
            state = "given_up"
        with self._sessions.session() as session:
            # The first failure, giving up and success are news. The tries between them are not.
            if state != "waiting" or tries == 0:
                self._audit.record(
                    SENT if state == "sent" else NOT_SENT, "alert", alert_id,
                    {"about": about, "reason_code": code, "gives_up": state == "given_up"}
                    if code else {"about": about},
                    category=AuditCategory.SECURITY, actor=THE_APP, session=session,
                    result=AuditResult.SUCCEEDED if state == "sent" else AuditResult.FAILED,
                )  # fmt: skip
            session.execute(
                sa.update(AlertRow)
                .where(AlertRow.id == alert_id)
                .values(
                    state=state, problem=problem, tries=tries + 1,
                    next_try_at=now + timedelta(seconds=WAITS[min(tries, len(WAITS) - 1)]),
                )
            )  # fmt: skip

    # -- parts ------------------------------------------------------------------------- #

    def _post(self, url: str, says: str) -> None:
        try:
            with self._egress.client(
                EgressPurpose.NOTIFICATION, timeout=TIME_LIMIT, follow_redirects=False
            ) as client:
                answer = client.post(url, json={"text": says})
        except httpx.HTTPError as error:
            raise AlertNotSentError("The app could not reach the address for alerts.") from error
        if not answer.is_success:
            raise AlertNotSentError(f"The address for alerts said HTTP {answer.status_code}.")

    def _allow(self, place: AlertPlace) -> None:
        for rule in self._rules():
            if (rule.host, rule.port) == (place.host, place.port) and (
                rule.internal or not place.internal
            ):
                return
        self._egress.allow(
            place.host, place.port, EgressPurpose.NOTIFICATION, internal=place.internal, note=_NOTE
        )

    def _take_back(self, place: AlertPlace) -> None:
        """Only what this module allowed itself. The notifications have addresses too."""
        for rule in self._rules():
            if (rule.host, rule.port, rule.note) == (place.host, place.port, _NOTE):
                self._egress.take_back(rule.id)

    def _rules(self) -> Sequence[EgressRule]:
        return [it for it in self._egress.rules() if it.purpose is EgressPurpose.NOTIFICATION]


def _publish(alert_id: str, about: str, object_id: str) -> None:
    try:
        events.publish(TOPIC, {"alert_id": alert_id, "about": about, "object_id": object_id})
    except Exception as error:  # the alert itself matters more
        _log.warning("An alert was not published (%s).", type(error).__name__)


def _alert(row: AlertRow) -> Alert:
    return Alert(
        id=row.id,
        about=row.about,
        object_id=row.object_id,
        says=row.says,
        made_at=row.made_at,
        state=row.state,
        problem=row.problem,
    )
