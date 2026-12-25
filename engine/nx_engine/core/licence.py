"""The licence of a team server: a signed file with an end date, checked without the internet (NFR-2, E02.4).

When it ends, new training stops. Everything that is there goes on: models answer, data can be read, exported and
backed up. A module asks `licence.need()` before it starts training. The desktop app has no licence file.

Dates are days in UTC, and the last day counts. docs/decisions/E02.4.md says how a licence is made.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

import sqlalchemy as sa
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import db, host
from .errors import AppError, RefusedError
from .models import ServerRow
from .types import utc_now

SCHEMA: Final = "nx.licence/v1"
WARN_BEFORE: Final = timedelta(days=30)
"""(proposed)"""
CLOCK_MAY_DIFFER: Final = timedelta(days=1)
KEYS: Final = Path(__file__).with_name("licence_keys.json")
"""The public keys that a licence can be signed with. They are not those of the releases: whoever writes licences
must not be able to sign an update."""

log = logging.getLogger(__name__)


class State(StrEnum):
    """How the licence is."""

    NONE = "none"
    """The server has no licence file. Nothing is refused."""
    VALID = "valid"
    ENDS_SOON = "ends_soon"
    ENDED = "ended"
    NOT_VALID = "not_valid"
    """There is a file, and it does not count. `problem` says why."""


@dataclass(frozen=True, slots=True)
class Licence:
    """What a licence file says."""

    id: str
    customer: str
    issued_on: date
    ends_on: date


class LicenceNotValidError(RefusedError):
    """The licence file cannot be used."""

    code = "core.licence_not_valid"
    title = "The licence file cannot be used"

    def __init__(self, detail: str) -> None:
        super().__init__(
            detail,
            next_step="Put the file that you got from us into the secret of the installation, without a change, "
            "then restart the server.",
        )


class LicenceEndedError(RefusedError):
    """New training stops. Models go on answering."""

    code = "core.licence_ended"
    title = "The licence has ended"

    def __init__(self, licence: Licence, today: date) -> None:
        super().__init__(
            f"The licence of {licence.customer} ended on {licence.ends_on}, and this server says that today is "
            f"{today}. New training is off. Models that are there go on answering.",
            next_step="Put a new licence file into the secret of the installation. If the date of the server is "
            "wrong, correct its clock.",
        )


class LicenceEndsSoonError(AppError):
    """A warning, 30 days before."""

    code = "core.licence_ends_soon"
    status = 200
    title = "The licence ends soon"

    def __init__(self, licence: Licence, today: date) -> None:
        days = (licence.ends_on - today).days
        when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
        super().__init__(
            f"The licence of {licence.customer} ends {when}, on {licence.ends_on}. After that, no new training "
            "starts. Models that are there go on answering.",
            next_step="Ask for a new licence file, and put it into the secret of the installation.",
        )


class ClockError(RefusedError):
    """The date of the server cannot be right."""

    code = "core.clock_wrong"
    status = 503
    title = "The clock of the server is wrong"

    def __init__(self, now: datetime, reason: str) -> None:
        super().__init__(
            f"The clock of this server says {now:%Y-%m-%d %H:%M} UTC, but {reason}. Dates in records, the end of "
            "the licence and the sign-in depend on it.",
            next_step="Correct the clock of the computers in your cluster, for example with NTP.",
        )


@dataclass(frozen=True, slots=True)
class Standing:
    """What the licence allows now."""

    state: State
    today: date
    """The day that counts. A clock that was turned back does not make a licence longer."""
    licence: Licence | None = None
    problem: AppError | None = None
    clock: ClockError | None = None

    @property
    def days_left(self) -> int | None:
        """The days after today on which training may start."""
        return max((self.licence.ends_on - self.today).days, 0) if self.licence else None

    @property
    def problems(self) -> list[AppError]:
        """Everything that somebody has to look at."""
        return [it for it in (self.clock, self.problem) if it]


def signed_bytes(licence: Mapping[str, Any]) -> bytes:
    """What the signature covers. The order and the line breaks of the file do not matter."""
    return json.dumps(licence, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def read(text: str, keys: Mapping[str, str]) -> Licence:
    """Check the signature of a licence file, and return what it says."""
    try:
        data = json.loads(text)
        content, name = data["licence"], str(data["key"])
        signature = base64.b64decode(data["ed25519"], validate=True)
        schema = content["schema"]
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise LicenceNotValidError("The licence file cannot be read.") from None
    if name not in keys:
        raise LicenceNotValidError(
            f"The licence file is signed with the key {name[:40]}, which this version does not know."
        )
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[name]))
        key.verify(signature, signed_bytes(content))
    except InvalidSignature:
        raise LicenceNotValidError("The licence file was changed after it was signed.") from None
    if schema != SCHEMA:
        raise LicenceNotValidError("The licence file is for another version of the app.")
    return Licence(
        id=content["id"],
        customer=content["customer"],
        issued_on=date.fromisoformat(content["issued_on"]),
        ends_on=date.fromisoformat(content["ends_on"]),
    )


def trusted_keys() -> dict[str, str]:
    """The keys of this version."""
    entries = json.loads(KEYS.read_text(encoding="utf-8"))["keys"]
    return {it["id"]: it["ed25519"] for it in entries if not it.get("withdrawn")}


def standing(now: datetime | None = None) -> Standing:
    """Return how the licence of this server is. In the desktop app there is none."""
    now = now or utc_now()
    server = host.current().server
    if server is None:
        return Standing(State.NONE, now.date())
    return judge(server.licence, now, _latest_time())


def judge(text: str | None, now: datetime, seen: datetime | None) -> Standing:
    """Decide what a licence file allows. `seen` is the latest time that this server has known."""
    clock = None
    if seen and now < seen - CLOCK_MAY_DIFFER:
        clock = ClockError(now, f"it was {seen:%Y-%m-%d %H:%M} UTC here before")
    today = max(now, seen or now).astimezone(UTC).date()
    if text is None:
        return Standing(State.NONE, today, clock=clock)
    try:
        licence = read(text, trusted_keys())
    except LicenceNotValidError as error:
        return Standing(State.NOT_VALID, today, problem=error, clock=clock)
    if today < licence.issued_on - CLOCK_MAY_DIFFER:
        early = ClockError(now, f"the licence was written on {licence.issued_on}")
        return Standing(State.NOT_VALID, today, licence, clock=clock or early)
    if today > licence.ends_on:
        ended = LicenceEndedError(licence, today)
        return Standing(State.ENDED, today, licence, ended, clock)
    if licence.ends_on - today <= WARN_BEFORE:
        soon = LicenceEndsSoonError(licence, today)
        return Standing(State.ENDS_SOON, today, licence, soon, clock)
    return Standing(State.VALID, today, licence, clock=clock)


def need() -> None:
    """Call this before new training starts. Raises LicenceEndedError, LicenceNotValidError or ClockError."""
    found = standing()
    if found.state in (State.ENDED, State.NOT_VALID):
        raise found.problem or found.clock or LicenceNotValidError("The licence cannot be checked.")


def _latest_time() -> datetime | None:
    with db.read_session() as session:
        return session.scalar(sa.select(ServerRow.latest_time))


def note_time(now: datetime) -> None:
    """Remember how late it is, so that a clock that is turned back is noticed."""
    with db.session() as session:
        row = session.scalars(sa.select(ServerRow)).one()
        if row.latest_time is None or row.latest_time < now:
            row.latest_time = now
