"""Contract of `api`: the way in for the user's own scripts (INT-1).

A script on the same computer calls the same routes as the screens, at an address of its own and with a key.
It is off until the user turns it on. See docs/decisions/E21.1.md.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import AppError, InvalidError, NotFoundError, RefusedError
from nx_engine.core.types import ContractModel, UtcDatetime

DEFAULT_PORT = 17861
"""(proposed) Next to the port of the router, 17860."""
LONGEST_DAYS = 366
"""(proposed) A key that somebody forgot is a risk, so none works for longer."""
MAX_NAME_LENGTH = 100


class AccessState(StrEnum):
    OFF = "off"
    STARTING = "starting"
    RUNNING = "running"
    PORT_TAKEN = "port_taken"
    """Another program uses the port. The app tries again until it is free."""


class Access(ContractModel):
    """Whether scripts can call the app, and where."""

    on: bool
    """What the user wants. `state` says what is."""
    state: AccessState
    port: int
    address: str
    reason: str
    next_step: str | None = None


class KeyKind(StrEnum):
    SCRIPT = "script"
    """For a program of the user. It can do what the user can do."""
    AGENT = "agent"
    """For a coding agent (INT-7). It opens only the routes of the tools for agents, and a person confirms what
    costs money or deletes something."""


class ApiKey(ContractModel):
    """What the app knows about a key. The key itself is not kept."""

    id: str
    name: str
    kind: KeyKind = KeyKind.SCRIPT
    ending: str
    """The last four characters, to tell keys apart."""
    created_at: UtcDatetime
    ends_at: UtcDatetime
    taken_back_at: UtcDatetime | None = None
    last_used_at: UtcDatetime | None = None
    """Right to about a minute."""


class NewApiKey(ContractModel):
    """The answer that makes a key. No other answer ever holds it."""

    key: str
    info: ApiKey


class KeyEndInvalidError(InvalidError):
    """A key ends in the future, and not too late."""

    code = "api.key_end_invalid"

    def __init__(self) -> None:
        super().__init__(
            f"A key has to end in the future, and within {LONGEST_DAYS} days.",
            next_step="Choose an earlier day. You can make a new key before this one ends.",
        )


class KeyNameMissingError(InvalidError):
    """The name is empty."""

    code = "api.key_name_missing"

    def __init__(self) -> None:
        super().__init__(
            "The name of the key is empty.",
            next_step="Write which script it is for, for example “Night upload”.",
        )


class KeyNotFoundError(NotFoundError):
    """No key has this ID."""

    code = "api.key_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This key does not exist.", next_step="Go back to the list of keys and look again."
        )


# What a script gets when it is not let in. The door answers with these, see `modules/api/door.py`.


class KeyMissingError(RefusedError):
    code = "api.key_missing"
    status = 401
    title = "No key"

    def __init__(self) -> None:
        super().__init__(
            "This call carries no key.",
            next_step="Make a key in the app under “API”, and send it as `Authorization: Bearer <key>`.",
        )


class KeyWrongError(RefusedError):
    code = "api.key_wrong"
    status = 401
    title = "Wrong key"

    def __init__(self) -> None:
        super().__init__(
            "The app does not know this key.",
            next_step="Check the key, or make a new one in the app under “API”. Each workspace has its own keys.",
        )


class KeyEndedError(RefusedError):
    code = "api.key_ended"
    status = 401
    title = "This key does not work any more"

    def __init__(self, name: str, *, taken_back: bool) -> None:
        why = "was taken back" if taken_back else "has ended"
        super().__init__(
            f"The key “{name}” {why}.", next_step="Make a new one in the app under “API”."
        )


class WebPageRefusedError(RefusedError):
    code = "api.web_page_refused"

    def __init__(self) -> None:
        super().__init__(
            "This call comes from a web page. Only programs on this computer can call the app.",
            next_step="Call the app from a script, not from a page in a browser.",
        )


class WrongAddressError(RefusedError):
    code = "api.wrong_address"

    def __init__(self, address: str) -> None:
        super().__init__(
            "This call uses another name for this computer.",
            next_step=f"Use the address {address}.",
        )


class InternalRouteError(RefusedError):
    code = "api.route_internal"

    def __init__(self) -> None:
        super().__init__(
            "This route is only for the app itself.",
            next_step="Look in the reference in the app, under “API”, for the routes that a script can use.",
        )


class TooFastError(AppError):
    code = "api.too_fast"
    status = 429
    title = "Too many calls"

    def __init__(self, reason: str, wait_seconds: int) -> None:
        super().__init__(
            reason,
            next_step=f"Wait {wait_seconds} s, as the header `Retry-After` says, then send the call again.",
        )
        self.wait_seconds = wait_seconds


@runtime_checkable
class Api(Protocol):
    """What `api` offers."""

    def access(self) -> Access:
        """Return whether scripts can call the app now, and where."""
        ...

    def change_access(self, *, on: bool, port: int) -> Access:
        """Turn the API on or off, or move it to another port. Calls that are under way are ended when it is
        turned off."""
        ...

    def list_keys(self) -> Sequence[ApiKey]:
        """Return every key, newest first, also those that do not work any more."""
        ...

    def make_key(self, name: str, ends_at: datetime, kind: KeyKind = KeyKind.SCRIPT) -> NewApiKey:
        """Make a key. Raises `KeyNameMissingError` and `KeyEndInvalidError`."""
        ...

    def take_back_key(self, key_id: str) -> ApiKey:
        """End a key now, for good. Raises `KeyNotFoundError`."""
        ...


def check_new_key(name: str, ends_at: datetime, now: datetime) -> str:
    """Return the name as it is stored. The module and its stand-in both ask this."""
    name = " ".join(name.split())
    if not name:
        raise KeyNameMissingError
    if not 0 < (ends_at - now).total_seconds() <= LONGEST_DAYS * 24 * 3600:
        raise KeyEndInvalidError
    return name
