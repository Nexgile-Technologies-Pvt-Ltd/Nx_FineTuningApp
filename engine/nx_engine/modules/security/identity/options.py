"""The address of the server, how long a session lasts, and the first setup."""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from nx_engine.contracts.security import AuditCategory, SecurityError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.models import Sessions, SettingRow

SETUP_CODE = "NX_SETUP_CODE"
"""The Helm chart makes a random one and shows how to read it."""
SHORTEST_SETUP_CODE = 24

_ADDRESS = "identity.address"
_LONGEST = "identity.longest_minutes"
_IDLE = "identity.idle_minutes"
_SETUP_CLOSED = "identity.setup_closed_at"


class ServerAddressError(SecurityError):
    code = "security.server_address_not_valid"
    next_step = "Enter the address that people type, such as https://models.example.com."


class LimitsError(SecurityError):
    code = "security.session_limits_not_valid"
    next_step = "Choose a session of 15 minutes to 24 hours, and 5 minutes or more without use."


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    longest: timedelta = timedelta(hours=8)
    """(proposed) One working day. Whoever is removed at the provider is out after this time."""
    idle: timedelta = timedelta(hours=1)
    """(proposed) Without any request."""

    def __post_init__(self) -> None:
        if not (
            timedelta(minutes=15) <= self.longest <= timedelta(hours=24)
            and timedelta(minutes=5) <= self.idle <= self.longest
        ):
            raise LimitsError("These times are not possible.")


class Options:
    def __init__(self, sessions: Sessions, audit: AuditService) -> None:
        self._sessions = sessions
        self._audit = audit

    def _read(self, *names: str) -> list[str | None]:
        with self._sessions.read_session() as session:
            rows = [session.get(SettingRow, name) for name in names]
            return [row.value if row else None for row in rows]

    # -- address --------------------------------------------------------------- #

    def address(self) -> str | None:
        return self._read(_ADDRESS)[0]

    def set_address(self, text: str) -> str:
        address = clean_address(text)
        with self._sessions.session() as session:
            self._audit.record(
                "security.server_address_changed", "server", "server", {"address": address},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            _write(session, _ADDRESS, address)
        return address

    # -- limits ---------------------------------------------------------------- #

    def limits(self) -> Limits:
        longest, idle = self._read(_LONGEST, _IDLE)
        if longest is None or idle is None:
            return Limits()
        return Limits(longest=timedelta(minutes=int(longest)), idle=timedelta(minutes=int(idle)))

    def set_limits(self, limits: Limits) -> None:
        longest, idle = (int(it.total_seconds() // 60) for it in (limits.longest, limits.idle))
        with self._sessions.session() as session:
            self._audit.record(
                "security.session_limits_changed", "server", "server",
                {"longest_minutes": longest, "idle_minutes": idle},
                category=AuditCategory.SECURITY, session=session,
            )  # fmt: skip
            _write(session, _LONGEST, str(longest))
            _write(session, _IDLE, str(idle))

    def is_new_day(self, name: str, now: datetime) -> bool:
        """Whether this is the first call with this name today."""
        today = now.date().isoformat()
        with self._sessions.session() as session:
            row = session.get(SettingRow, name)
            if row and row.value == today:
                return False
            _write(session, name, today)
            return True

    # -- first setup ------------------------------------------------------------ #

    def setup_is_open(self) -> bool:
        """Until the first admin has signed in through the provider."""
        return self._read(_SETUP_CLOSED)[0] is None

    def is_setup_code(self, text: str) -> bool:
        """The code opens the settings of the login, and nothing else. It stops working for
        good when the first admin has signed in."""
        code = os.environ.get(SETUP_CODE, "")
        if len(code) < SHORTEST_SETUP_CODE:
            return False
        same = secrets.compare_digest(digest(code), digest(text))
        return same and self.setup_is_open()

    def close_setup(self, session: Session) -> bool:
        if session.get(SettingRow, _SETUP_CLOSED):
            return False
        self._audit.record(
            "security.setup_closed", "server", "server",
            category=AuditCategory.SECURITY, session=session,
        )  # fmt: skip
        _write(session, _SETUP_CLOSED, utc_now().isoformat())
        return True


def clean_address(text: str) -> str:
    place = urlsplit(text.strip().rstrip("/"))
    try:
        port = place.port
    except ValueError:
        port = -1
    name = place.hostname or ""
    encrypted = place.scheme == "https" or (
        place.scheme == "http" and name in ("localhost", "127.0.0.1")
    )
    if not (encrypted and name) or port == -1 or place.path or place.query or place.username:
        raise ServerAddressError("This is not the address of a server with encryption (https).")
    return f"{place.scheme}://{place.netloc.lower()}"


def digest(text: str) -> str:
    """How codes and tokens are kept. They are long and random, so nobody can guess them back."""
    return hashlib.sha256(text.encode()).hexdigest()


def _write(session: Session, name: str, value: str) -> None:
    if row := session.get(SettingRow, name):
        row.value = value
    else:
        session.add(SettingRow(name=name, value=value))
