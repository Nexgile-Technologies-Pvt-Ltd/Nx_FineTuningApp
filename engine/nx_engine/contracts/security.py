"""What the `security` module offers the other modules.

Three parts, and nearly every module needs all of them:

    security.audit.record("sources.source_added", "source", source_id, {"kind": "s3"})
    security.secrets.put(name, value)      get(name)      delete(name)
    security.egress.check(url, purpose)    client(purpose)

The rules behind them:

* **Audit.** Record every change. When the log cannot be written, `record`
  raises, and the change must not happen. Reading data goes on: use
  `record_read`, which never raises.
* **Secrets.** Never keep a password or a key anywhere else, not even for a
  moment in a file, a log, an error message or a command line.
* **Egress.** Nothing leaves the computer without a check. When the check cannot
  run, the answer is no. Use `client` for HTTP, so that no redirect is missed.

This file needs nothing outside the standard library. Times are UTC.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Final, Protocol, Self, final, runtime_checkable

if TYPE_CHECKING:
    import httpx


class SecurityError(Exception):
    """Every error names a stable code, a plain sentence and a next step.

    The text never holds a secret, a prompt or document text.
    """

    code = "security.error"
    next_step = "Try again. If it happens again, open Security and look at the activity log."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


# --------------------------------------------------------------------------- #
# Activity log
# --------------------------------------------------------------------------- #


class AuditCategory(StrEnum):
    """The kinds of action in ADM-4, and three that the app needs itself."""

    DATA_READ = "data_read"
    GENERATION = "generation"
    """A call to a model: pairs, teacher answers, judges, tests."""
    JOB = "job"
    TEST = "test"
    APPROVAL = "approval"
    DEPLOYMENT = "deployment"
    POLICY_CHANGE = "policy_change"
    CHANGE = "change"
    """Any other change to data. The default."""
    SECURITY = "security"
    """Secrets, allowed addresses and encryption."""
    SYSTEM = "system"
    """What the app does by itself, such as an upgrade or a restored backup."""


class AuditResult(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUSED = "refused"
    CANCELLED = "cancelled"


class ActorKind(StrEnum):
    USER = "user"
    """In the desktop app this is always the person at the computer. There is no login."""
    SYSTEM = "system"
    """The app itself, for example a schedule."""
    AGENT = "agent"
    """A program that calls the gateway with its own key."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Actor:
    kind: ActorKind
    name: str
    id: str = ""
    """Who it is on the team server, whatever their name is later. Empty for the local user
    and for the app itself."""


LOCAL_USER: Final = Actor(kind=ActorKind.USER, name="Local user")
THE_APP: Final = Actor(kind=ActorKind.SYSTEM, name="Nx FineTuningApp")

type DetailValue = str | int | bool | None
type Details = Mapping[str, DetailValue]

MAX_DETAILS: Final = 30
MAX_DETAIL_LENGTH: Final = 300
"""Long enough for a name, an ID, a digest or a reason. Too short for a document."""

ACTION_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
DETAIL_KEY_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")

FORBIDDEN_DETAIL_WORDS: Final = frozenset(
    {
        "answer", "body", "completion", "content", "credential", "excerpt", "message",
        "messages", "passage", "passphrase", "password", "payload", "prompt", "question",
        "secret", "snippet", "text", "transcript",
    }
)  # fmt: skip
"""A detail whose key *ends* in one of these words would hold what the log must not
hold. `prompt_count`, `prompt_tokens` and `text_digest` are fine."""


class AuditDetailsError(SecurityError):
    """The details could hold document text, a prompt or a secret. Fix the call."""

    code = "security.audit_details_not_allowed"
    next_step = "Record an ID, a count or a digest instead of the text itself."


class AuditUnavailableError(SecurityError):
    """The log cannot be written, so nothing may be changed (NFR-7)."""

    code = "security.audit_unavailable"
    next_step = (
        "You can go on reading. Free some disk space or restart the app, then try the change again."
    )


def check_details(action: str, details: Details | None) -> dict[str, DetailValue]:
    """Refuse details that could hold text, prompts or secrets.

    The real log and the fake both call this, so a wrong call fails in your own
    tests and not at a customer.
    """
    if not ACTION_PATTERN.fullmatch(action):
        raise AuditDetailsError(
            f"“{action[:60]}” is not a valid action name.",
            next_step="Use your module and a verb, for example “datasets.version_frozen”.",
        )
    checked = dict(details or {})
    if len(checked) > MAX_DETAILS:
        raise AuditDetailsError(
            f"An entry can hold {MAX_DETAILS} details, and this one has {len(checked)}."
        )
    for key, value in checked.items():
        if not DETAIL_KEY_PATTERN.fullmatch(key):
            raise AuditDetailsError(
                "A detail has a name that is not allowed.",
                next_step="Use small letters, digits and _, for example “row_count”.",
            )
        if key.rsplit("_", 1)[-1] in FORBIDDEN_DETAIL_WORDS:
            raise AuditDetailsError(f"The detail “{key}” sounds like text or a secret.")
        if value is not None and not isinstance(value, str | int | bool):
            raise AuditDetailsError(
                f"The detail “{key}” is a {type(value).__name__}.",
                next_step="Use text, a whole number, true or false, or nothing.",
            )
        if isinstance(value, str) and (
            len(value) > MAX_DETAIL_LENGTH or "\n" in value or "\r" in value
        ):
            raise AuditDetailsError(
                f"The detail “{key}” is longer than one line of {MAX_DETAIL_LENGTH} characters."
            )
    return checked


def check_object(object_type: str, object_id: str) -> None:
    """Refuse a name of an object that could hold text. The real log and the fake both
    call this."""
    for value in (object_type, object_id):
        if len(value) > MAX_DETAIL_LENGTH or "\n" in value or "\r" in value:
            raise AuditDetailsError(
                f"The name of an object is longer than one line of {MAX_DETAIL_LENGTH} characters.",
                next_step="Record the ID of the object.",
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEntry:
    number: int
    """Counts up by one. The order comes from this, never from the clock."""
    id: str
    at: datetime
    actor: Actor
    action: str
    category: AuditCategory
    object_type: str
    object_id: str
    project_id: str | None
    result: AuditResult
    details: Details
    previous_digest: str
    """The digest of the entry before this one. 64 zeros for the first entry."""
    digest: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditFilter:
    """Everything left out means "all"."""

    text: str | None = None
    """Looks in the action, the object and the details."""
    categories: Sequence[AuditCategory] = ()
    results: Sequence[AuditResult] = ()
    action: str | None = None
    object_type: str | None = None
    object_id: str | None = None
    project_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditPage:
    entries: Sequence[AuditEntry]
    """Newest first."""
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditHead:
    """The last entry. Keep it outside this computer to prove later that nobody
    replaced the whole log."""

    number: int
    digest: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditCheck:
    intact: bool
    checked: int
    head: AuditHead | None
    first_damaged: int | None = None
    """The number of the first entry that was changed, removed or moved."""
    reason: str | None = None


@runtime_checkable
class Audit(Protocol):
    def record(
        self,
        action: str,
        object_type: str,
        object_id: str,
        details: Details | None = None,
        *,
        category: AuditCategory = AuditCategory.CHANGE,
        result: AuditResult = AuditResult.SUCCEEDED,
        project_id: str | None = None,
        actor: Actor | None = None,
        session: Any | None = None,
    ) -> AuditEntry:
        """Add one entry. Call it before you commit a change.

        `action` is your module and a verb: "datasets.version_frozen".

        Give your open database `session`, and the entry and the change are saved
        together or not at all. Without it the entry is saved at once.

        For something that cannot be undone or that leaves the app, such as a
        model call or a deployment, record `STARTED` before it and the end after it.

        Raises AuditUnavailableError when the log cannot be written: then do not
        make the change. Raises AuditDetailsError when the details could hold text,
        a prompt or a secret. Left out, `actor` is `identity.current()`. Only give another
        one for what the app does by itself (`THE_APP`) or for an agent.
        """
        ...

    def record_read(
        self,
        object_type: str,
        object_id: str,
        details: Details | None = None,
        *,
        action: str = "data.read",
        project_id: str | None = None,
        actor: Actor | None = None,
    ) -> None:
        """Note that training content was read, for example a document that was
        opened. One entry for a list or a job is enough: give the count.

        It does not raise when the log cannot be written, because reading goes on.
        The missed reads are counted, and the log says so when it works again."""
        ...

    def search(
        self, filter: AuditFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> AuditPage: ...

    def head(self) -> AuditHead | None:
        """The last entry, or None when the log is empty."""
        ...

    def verify(self, expected: AuditHead | None = None) -> AuditCheck:
        """Read the whole log and name the first damaged place. With a head that
        was exported earlier, also check that the log still holds that entry."""
        ...

    def people(self, filter: AuditFilter | None = None) -> Sequence[Actor]:
        """Everybody who is in one of these entries, each one once. For example, all who
        changed a dataset. Compare them by `id`: a name can change."""
        ...


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #

MASK: Final = "•••"

SECRET_NAME_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]*(/[A-Za-z0-9][A-Za-z0-9._-]*){1,4}")
MAX_SECRET_NAME_LENGTH: Final = 200
MAX_SECRET_BYTES: Final = 32_768
"""Enough for a private SSH key or a service account file."""


VAULT_REFERENCE: Final = "vault:"
"""What a reference to a secret in a vault begins with."""


@final
class Secret:
    """A value that does not show itself.

    `str()`, `repr()`, an f-string and a log line all give •••. Call `reveal()`
    only where the value is used, and do not keep the result.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"Secret({MASK})"

    def __str__(self) -> str:
        return MASK

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash((Secret, self._value))

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("A secret cannot be saved or sent to another process.")


class SecretStoreState(StrEnum):
    READY = "ready"
    LOCKED = "locked"
    """The user has to unlock it first."""
    UNAVAILABLE = "unavailable"
    """There is no safe store. Secrets can only be used for this session."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SecretStoreStatus:
    state: SecretStoreState
    name: str
    """In words, for example "Windows Credential Manager"."""
    reason: str | None = None
    next_step: str | None = None


class SecretState(StrEnum):
    SAVED = "saved"
    SESSION_ONLY = "session_only"
    """Kept in memory. It is gone when the app closes."""
    NEEDS_ENTRY = "needs_entry"
    """It is not on this computer, or it is damaged. The user has to enter it again."""
    IN_VAULT = "in_vault"
    """The app has only a reference, and reads the value from the customer's vault (SRC-3)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SecretInfo:
    """What the app may show about a secret. Never the value."""

    name: str
    label: str
    state: SecretState
    updated_at: datetime
    screen_path: str | None = None
    """Where the user can enter it again, for example "/sources/<id>/settings"."""
    reference: str | None = None
    """Where the value lies in a vault: "vault:claims/crm/login#password". This is not secret."""


class SecretNameError(SecurityError):
    code = "security.secret_name_not_allowed"
    next_step = "Use your module, the object and the field: “sources/<source id>/client_secret”."


class SecretTooLongError(SecurityError):
    code = "security.secret_too_long"
    next_step = "Check that you chose the right file or text."


class SecretNotFoundError(SecurityError):
    """Nobody ever saved this secret here, or it was deleted."""

    code = "security.secret_not_found"
    next_step = "Enter it in the settings of the connection that needs it."


class SecretNeedsEntryError(SecurityError):
    """It was saved once, but the store gives nothing, an old value or a damaged one."""

    code = "security.secret_needs_entry"
    next_step = "Enter it again in the settings of the connection that needs it."


class SecretStoreUnavailableError(SecurityError):
    """There is no safe place to save it, so it was not saved (DSK-11)."""

    code = "security.secret_store_unavailable"
    next_step = "Use the secret for this session only, or set up a secret store and try again."


class SecretStoreLockedError(SecurityError):
    code = "security.secret_store_locked"
    next_step = "Unlock the secret store, then try again."


class ServerKeyLockedError(SecretStoreLockedError):
    """The customer has taken back the key of the team server, or its key service does not answer for too long.
    No stored file and no password can be read until it is there again. Do not take it for a damaged file."""

    code = "security.server_key_locked"
    status = 503
    title = "The data of this server is locked"
    next_step = "Ask the admin of this server."


class VaultUnavailableError(SecretStoreLockedError):
    """The vault of the customer does not answer. The value is still there, so wait and try again."""

    code = "security.vault_unavailable"
    status = 503
    title = "The vault does not answer"
    next_step = "Try again in a few minutes. If it stays like this, ask an admin of the vault."


class VaultRefusedError(SecretNeedsEntryError):
    """The vault of the customer answers, and says no. To try again does not help."""

    code = "security.vault_refused"
    title = "The vault says no"
    next_step = "Ask an admin of the vault whether this app may read it."


class SecretNotInVaultError(SecretNeedsEntryError):
    code = "security.secret_not_in_vault"
    title = "This is not in the vault"
    next_step = "Check the reference, or ask an admin of the vault."


class VaultReferenceError(SecurityError):
    code = "security.vault_reference_not_valid"
    status = 422
    title = "The app cannot use this reference"
    next_step = f"Write it like this: {VAULT_REFERENCE}<name of the vault>/<path>#<field>"


def check_secret(name: str, value: str | Secret) -> Secret:
    """Refuse a name or a value that cannot be saved. The real store and the fake
    both call this."""
    if len(name) > MAX_SECRET_NAME_LENGTH or not SECRET_NAME_PATTERN.fullmatch(name):
        raise SecretNameError("This is not a valid name for a secret.")
    secret = value if isinstance(value, Secret) else Secret(value)
    size = len(secret.reveal().encode("utf-8", "surrogatepass"))
    if size == 0:
        raise SecretNameError("The secret is empty.", next_step="Enter a value.")
    if size > MAX_SECRET_BYTES:
        raise SecretTooLongError(
            f"The secret has {size:,} bytes. The app can keep up to {MAX_SECRET_BYTES:,}."
        )
    return secret


@runtime_checkable
class Secrets(Protocol):
    """Secrets belong to the open workspace. The same name in another workspace is
    another secret."""

    def put(
        self,
        name: str,
        value: str | Secret,
        *,
        label: str | None = None,
        screen_path: str | None = None,
        session_only: bool = False,
    ) -> SecretInfo:
        """Save a secret in the operating system's store, over an earlier value.

        `name` is "<module>/<object id>/<field>". `label` is what the user reads
        when it has to be entered again: "Client secret of “Claims share”".

        A value that begins with "vault:" is a reference to a vault of the customer. The
        app reads it once now, and keeps only the reference. `get` then gives the value
        from the vault, so your module does nothing for it.

        Raises SecretStoreUnavailableError when there is no safe store. Then offer
        the user `session_only=True`, and never choose it for them.
        Raises SecretStoreLockedError when the store waits for the user.
        For a reference: VaultReferenceError, VaultRefusedError, SecretNotInVaultError or
        VaultUnavailableError."""
        ...

    def get(self, name: str) -> Secret:
        """Ask for it each time you use it, because it can change in a vault.

        Raises SecretNotFoundError, SecretNeedsEntryError (also when a vault does not have it
        any more) or SecretStoreLockedError (also when a vault does not answer)."""
        ...

    def delete(self, name: str) -> None:
        """Remove it from the store. Nothing happens when it is not there."""
        ...

    def list(self) -> Sequence[SecretInfo]:
        """The secrets of this workspace. After a move to a new computer, those with
        `NEEDS_ENTRY` have to be entered again."""
        ...

    def status(self) -> SecretStoreStatus: ...

    def mask(self, text: str) -> str:
        """Replace each secret that was used since the start with •••. Pass text that
        comes from outside, such as the error of a library, through this first."""
        ...


# --------------------------------------------------------------------------- #
# Outgoing connections
# --------------------------------------------------------------------------- #


class EgressPurpose(StrEnum):
    """Why the app connects. An address that is allowed for one purpose is not
    allowed for another."""

    SOURCE_SYNC = "source_sync"
    """Read documents or traces from a source of the customer."""
    MODEL_CALL = "model_call"
    """Send prompts to a hosted model, or to a model server that the user runs."""
    MODEL_DOWNLOAD = "model_download"
    """Fetch a base model or its description."""
    TRAINING_SERVER = "training_server"
    """Send datasets to the user's own GPU server, and bring weights back."""
    PACK_DOWNLOAD = "pack_download"
    """Fetch an add-on such as the training pack."""
    APP_UPDATE = "app_update"
    LIST_UPDATE = "list_update"
    """Fetch new prices, licence terms or retirement dates."""
    NOTIFICATION = "notification"
    """Send a message by email, Slack, Teams or webhook."""
    TEAM_SERVER = "team_server"
    """Work on a team server from the desktop app."""
    TICKETS = "tickets"
    """Ask for an approval in ServiceNow or Jira, and read the answer."""
    DOCUMENT_READING = "document_reading"
    """Send documents to a reader that the company runs."""
    VAULT = "vault"
    """Read a password or a key from the vault of the customer (SRC-3)."""
    KEY_SERVICE = "key_service"
    """Ask the key service of the customer whether the server may go on reading (ADM-5)."""
    EXPORT = "export"
    """Send results to a system the user chose, such as MLflow."""
    IDENTITY_PROVIDER = "identity_provider"
    """Ask the login service of the company for its keys, and who signed in. Only the team
    server does this (ADM-1)."""
    LOCAL_PROCESS = "local_process"
    """Talk to a process that this app started, on this computer only. It needs no
    permission, and it is refused for every address except 127.0.0.1 and ::1."""
    NOT_DECLARED = "not_declared"
    """A library tried to connect by itself. Always refused, and shown to the user."""


class EgressRefusal(StrEnum):
    NOT_ALLOWED = "not_allowed"
    """Nobody allowed this address for this purpose. The user can allow it."""
    INTERNAL_ADDRESS = "internal_address"
    """The name leads to an address inside the network. The user can allow it."""
    NOT_ENCRYPTED = "not_encrypted"
    """Plain HTTP to a computer outside the network. Inside, it needs a permission for
    an internal address."""
    BAD_ADDRESS = "bad_address"
    NAME_NOT_FOUND = "name_not_found"
    BLOCKED_BY_POLICY = "blocked_by_policy"
    """The company's settings do not let the user allow it."""
    OFFLINE_MODE = "offline_mode"
    OUTSIDE_REGION = "outside_region"
    """The organisation keeps its data in some regions, and this address is not in one of them, or nobody has
    said where it is. An admin can say it."""
    CHECK_FAILED = "check_failed"
    """The check itself could not run, so the answer is no."""


class EgressRefusedError(SecurityError):
    """The connection must not happen. There is no way around this error."""

    code = "security.egress_refused"
    next_step = "Open Security, then “Outgoing connections”, and allow the address if you trust it."

    def __init__(
        self,
        detail: str,
        *,
        refusal: EgressRefusal,
        purpose: EgressPurpose | None = None,
        host: str | None = None,
        port: int | None = None,
        can_be_allowed: bool = False,
        next_step: str | None = None,
    ) -> None:
        super().__init__(detail, next_step=next_step)
        self.refusal = refusal
        self.purpose = purpose
        self.host = host
        self.port = port
        self.can_be_allowed = can_be_allowed
        """True when the screen may offer "Allow this address"."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EgressPermit:
    """The answer "yes". It covers one connection, now, to these addresses only."""

    purpose: EgressPurpose
    scheme: str
    host: str
    port: int
    addresses: Sequence[str]
    """The IP addresses that were checked. Connect to one of these, and do not look
    the name up again: a second answer could lead somewhere else."""
    rule_id: str | None = None
    """The permission that covers it. None for a process of this app."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EgressRule:
    """An address that the user, or the company, allowed for one purpose."""

    id: str
    purpose: EgressPurpose
    host: str
    """A full name such as "contoso.sharepoint.com", an IP address, or
    "*.example.com" for every name below example.com."""
    port: int
    internal: bool = False
    """Whether it may lead to an address inside the network."""
    note: str = ""
    added_at: datetime
    managed: bool = False
    """Set by the company. The user cannot take it back."""
    region: str | None = None
    """Where this computer is, such as "eu-central-1". From its name, or an admin has said it."""


class EgressState(StrEnum):
    OPEN = "open"
    DONE = "done"
    FAILED = "failed"
    REFUSED = "refused"


@dataclass(frozen=True, slots=True, kw_only=True)
class EgressConnection:
    """One line on the screen "Outgoing connections". No path, query or content."""

    id: str
    purpose: EgressPurpose
    host: str
    port: int
    started_at: datetime
    ended_at: datetime | None = None
    state: EgressState
    bytes_sent: int = 0
    bytes_received: int = 0
    refusal: EgressRefusal | None = None


@runtime_checkable
class OpenConnection(Protocol):
    """A connection that is not HTTP, such as SSH. Count what goes through it."""

    @property
    def permit(self) -> EgressPermit: ...

    def count(self, *, sent: int = 0, received: int = 0) -> None: ...


@runtime_checkable
class Egress(Protocol):
    def check(self, url: str, purpose: EgressPurpose) -> EgressPermit:
        """May this app connect to `url` for this purpose?

        Returns a permit, or raises EgressRefusedError. It never returns False, so a
        forgotten `if` cannot open a connection. Use `client` for HTTP. `check` alone
        is for a screen that wants to know beforehand."""
        ...

    def client(self, purpose: EgressPurpose, **options: Any) -> httpx.Client:
        """The shared HTTP client. It checks each request and each redirect, uses the
        company's proxy and certificates, and notes the address, the size and the time.

        `options` go to `httpx.Client`. `transport`, `mounts`, `proxy`, `verify` and
        `trust_env` belong to the app and are refused. Close it after use:
        `with egress.client(purpose) as http:`."""
        ...

    def async_client(self, purpose: EgressPurpose, **options: Any) -> httpx.AsyncClient: ...

    def connection(
        self, url: str, purpose: EgressPurpose
    ) -> AbstractContextManager[OpenConnection]:
        """For everything that is not HTTP: `with egress.connection("ssh://gpu1:22", ...)`.
        Connect to one of `permit.addresses`."""
        ...

    def worker_environment(self) -> Mapping[str, str]:
        """Environment variables for each process that the app starts. They turn off
        the usage tracking and the downloads of the libraries that we know."""
        ...

    def rules(self) -> Sequence[EgressRule]: ...

    def allow(
        self,
        host: str,
        port: int,
        purpose: EgressPurpose,
        *,
        internal: bool = False,
        note: str = "",
    ) -> EgressRule:
        """Only call this when the user said yes to this address and this purpose."""
        ...

    def take_back(self, rule_id: str) -> None: ...


# --------------------------------------------------------------------------- #
# Encryption of the workspace
# --------------------------------------------------------------------------- #


class WorkspaceLock(StrEnum):
    """Why the workspace cannot be opened yet."""

    STORE_LOCKED = "store_locked"
    """The user has to unlock the secret store of the computer."""
    NEEDS_RECOVERY_KEY = "needs_recovery_key"
    """The key is not on this computer. The recovery key opens the workspace."""
    NO_STORE = "no_store"
    """A new workspace on a computer without a secret store. The user gets a recovery
    key and enters it at each start."""
    KEY_LOST = "key_lost"
    """The key is not on this computer, and nobody ever saved a recovery key."""


class WorkspaceLockedError(SecurityError):
    """The workspace is there, and nothing in it was changed."""

    code = "security.workspace_locked"
    next_step = "Enter the recovery key of this workspace."

    def __init__(self, reason: WorkspaceLock, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail, next_step=next_step)
        self.reason = reason


class WrongRecoveryKeyError(SecurityError):
    code = "security.wrong_recovery_key"
    next_step = "Compare it with the copy that you saved, and enter it again."


class WorkspaceDamagedError(SecurityError):
    """The app changes nothing and makes no new workspace in its place."""

    code = "security.workspace_damaged"
    next_step = "Put the workspace back from a backup. The app has not changed any file."


class KeyFileDamagedError(SecurityError):
    code = "security.key_file_damaged"
    next_step = (
        "Put the file “workspace-key.json” back from a backup of the workspace folder. "
        "The app has not changed any file."
    )


class EncryptionMissingError(SecurityError):
    """The app never opens a workspace without encryption instead."""

    code = "security.encryption_missing"
    next_step = "Install the app again. Your workspace was not changed."


class FileDamagedError(SecurityError, ValueError):
    code = "security.file_damaged"
    next_step = "Import the file again, or put it back from a backup."


class FileWriter(Protocol):
    def write(self, data: Any, /) -> int: ...

    def finish(self, name: str) -> None:
        """Write the end. Without it the file cannot be opened. `name` ties the content
        to its place: use the digest that the file is stored under."""
        ...


@runtime_checkable
class PrivateFolder(Protocol):
    """A folder with readable copies for a worker, for as long as the worker needs them."""

    @property
    def path(self) -> Path: ...

    def close(self) -> None:
        """Delete the folder. What cannot be deleted now goes at the next start."""
        ...

    def __enter__(self) -> Self: ...

    def __exit__(self, *_error: object) -> None: ...


@runtime_checkable
class WorkspaceFiles(Protocol):
    """Every file that the app keeps goes through here (DSK-12)."""

    def writer(self, target: BinaryIO) -> FileWriter:
        """Encrypt what is written, into a file that was opened for writing in binary."""
        ...

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        """Read it back, from any place. Raises FileDamagedError as soon as a part that
        was changed is read, and at once when the file was cut off or has another name.
        Closing the reader closes `source`."""
        ...

    def private_folder(self) -> PrivateFolder:
        """For a worker that can only read plain files, such as a model server. Only the
        user of the computer can open the folder. Close it as soon as the worker is done."""
        ...

    def lock_folder(self, folder: Path) -> None:
        """Encrypt each file in place, for what a worker left there and may need again, such as
        checkpoints. Call it when the worker has ended, and for all folders without a worker
        when the app starts: a power cut may have left one readable. Doing it twice is fine."""
        ...

    def unlock_folder(self, folder: Path) -> None:
        """Make the files readable for a worker, or for you. Then lock the folder again.
        Raises FileDamagedError when a file was changed. That file stays locked."""
        ...

    def for_project(self, project_id: str) -> WorkspaceFiles:
        """The same with a key and private folders for this project only (NFR-4). Use it for
        whatever belongs to one project, such as the checkpoints of its runs. Read a file the
        same way as you wrote it, because the keys differ."""
        ...


# --------------------------------------------------------------------------- #
# Files from outside
# --------------------------------------------------------------------------- #


class UnsafeFileError(SecurityError):
    """The file is not taken in. It could run, or it is not what its name says."""

    code = "security.unsafe_file"
    next_step = "Ask the sender for weights in the safetensors format, and do not open this file."


class MalwareFoundError(UnsafeFileError):
    code = "security.malware_found"
    next_step = "Delete the file, and tell your security team where it came from."

    def __init__(self, file: str, malware: str | None, program: str) -> None:
        name = f": {malware}" if malware else ""
        super().__init__(f"{program} found malware in “{file}”{name}.")
        self.file = file


class ScanFailedError(UnsafeFileError):
    """There is an antivirus program, and it could not look at the files. So they stay outside."""

    code = "security.scan_failed"
    next_step = "Bring the antivirus program of this computer in order, then try again."


@dataclass(frozen=True, slots=True, kw_only=True)
class ScanReport:
    files: int
    antivirus: str | None
    """The program that looked at the files as well. None: this computer has none that the app can
    ask, as on every Mac. Say so to the user, and never write "scanned for malware" then."""


@runtime_checkable
class FileScanner(Protocol):
    def check(self, files: Mapping[str, Path]) -> ScanReport:
        """Look at the files of a model from outside before you store or load them (NFR-10).
        The names are those inside the model, such as "tokenizer/tokenizer.json".

        Lets only files through that cannot run: safetensors, JSON, text and tokenizers. The
        antivirus program of the computer sees all but the weights, if there is one.
        Raises UnsafeFileError, MalwareFoundError or ScanFailedError, and then no file is good."""
        ...


# --------------------------------------------------------------------------- #
# Who is acting (R2)
# --------------------------------------------------------------------------- #


class Right(StrEnum):
    """What somebody may do in a project. Each role has some of these (ADM-2), see docs/roles.md.

    A route names the one that it needs: `openapi_extra={"x-right": "build"}`. Then the engine lets
    nobody else in, and shows only the projects in which the person has this right. A route
    for things that all projects share says `"build everywhere"`."""

    LOOK = "look"
    """Dashboards, lists, logs and evidence packs. No text of documents or of training data."""
    READ_CONTENT = "read_content"
    """Documents, passages, training rows, test cases that are not blind, and answers of models."""
    REVIEW = "review"
    """Judge what somebody was asked to judge."""
    BUILD = "build"
    """Connect sources, prepare data, check the fit, train, distil, run tests."""
    SET_RULES = "set_rules"
    """Write the tests and the rules for a release."""
    READ_BLIND_TEST = "read_blind_test"
    APPROVE = "approve"
    """Decide about datasets, models and routing, and take a model out of the app."""
    MANAGE = "manage"
    """Settings of the server, budgets, prices and allowed models."""


class RightRequiredError(SecurityError):
    """Whoever is acting has no role for this. Only about things that they may know of: an object
    of another project is "not found" instead."""

    code = "security.right_required"
    next_step = "Ask an admin of the server for a role that may do this."


class OwnWorkError(SecurityError):
    """Nobody approves their own work, whatever their roles are (REG-5)."""

    code = "security.own_work_not_allowed"
    next_step = "Ask another person with the role Approver to decide."


@dataclass(frozen=True, slots=True, kw_only=True)
class Person:
    """Somebody who has signed in to the team server at least once."""

    id: str
    """The same as `Actor.id`."""
    name: str
    email: str | None
    """For finding somebody who is known already. It is no proof of who somebody is, and two
    people can have the same one."""
    is_shared: bool = False
    """An admin marked this account as one that several people use. It cannot stand for one
    person, for example as an approver."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DirectoryGroup:
    """A group at the login service of the company."""

    login: str
    """What a sign-in says about it: its ID, for example at Microsoft Entra, or else its name."""
    name: str


class Directory(Protocol):
    """The people and groups that the app knows from the login service. It never asks the login
    service, so somebody who has never signed in is missing when that sends no list (SCIM)."""

    def find(self, logins: Collection[str]) -> Mapping[str, str]:
        """The names of those who are there: people by email address in any case, groups by ID or
        name. The keys are the logins as they were asked. Somebody who is switched off is missing."""
        ...

    def groups(self) -> Sequence[DirectoryGroup]:
        """Every known group once, by name."""
        ...


@runtime_checkable
class Identity(Protocol):
    def current(self) -> Actor:
        """Who is acting now.

        In the desktop app this is always `LOCAL_USER`. On the team server it is the
        person who sent the request, or the one who started the job, and `THE_APP` for
        what the server does by itself. Compare people by `id`, never by `name`."""
        ...

    def can(self, right: Right, project_id: str | None = None) -> bool:
        """Whether whoever is acting has this right in a project, or with None for what all
        projects share. Always true in the desktop app, and for what the server does by itself.

        The engine checks the right of each route before your code runs. Ask here only when the
        same route shows more to some people than to others."""
        ...

    def check_not_own_work(self, made_by: Collection[str]) -> None:
        """Raises OwnWorkError when whoever is acting is one of these people. Give the
        `Actor.id` of everybody who built, trained, changed or wrote what is to be approved.

        In the desktop app it never raises: there is one user, who approves with a reason."""
        ...

    def whole_server(self, session: Any = None) -> AbstractContextManager[None]:
        """Within this block, your queries reach every project, whoever is acting. On the team
        server they otherwise see only the projects of that person, or of the project of a job.

        Use it for what the server has to do for all projects, such as deleting content that
        nothing uses any more, or adding up a budget. Never show what you find: say only "in
        use", or the sum. Give `session` to do it in a session that is already open."""
        ...

    def acting_as(self, actor: Actor) -> AbstractContextManager[None]:
        """Within this block, `current()` and the activity log name this actor, also in the
        threads of a request. Use it for a program that calls with a key of its own.

        Only the name changes. What the program may do stays what whoever is acting may do."""
        ...

    def people_with(self, right: Right, project_id: str | None = None) -> Sequence[Person]:
        """Everybody who has this right in the project now, or with None for what all projects
        share. The answer comes from the list of the login service, or else from the groups of
        their last sign-in. Empty in the desktop app."""
        ...

    def person(self, person_id: str) -> Person | None:
        """None when nobody with this ID is known, or when they cannot sign in any more."""
        ...

    def person_can(self, person_id: str, right: Right, project_id: str | None = None) -> bool:
        """Whether they would have this right if they signed in now. Ask before the app does
        something for somebody who is not there, such as sending a message."""
        ...

    def login_directory(self) -> Directory | None:
        """None in the desktop app, and while no login service is connected."""
        ...

    def server_address(self) -> str | None:
        """What people type to open the team server, such as "https://models.example.com".
        None in the desktop app, and until an admin has entered it."""
        ...


# --------------------------------------------------------------------------- #
# Time limits, legal holds and deletion
# --------------------------------------------------------------------------- #


class DataKind(StrEnum):
    """The kinds of data that can have a time limit of their own (ADM-10)."""

    DOCUMENT = "document"
    """The original of a document, with its text, its pictures and its passages."""
    DATASET = "dataset"
    """One version of a dataset."""
    CHECKPOINT = "checkpoint"
    """What a training run keeps to go on from. Not the finished model."""
    WEIGHTS = "weights"
    """The files of one model version."""
    LOG = "log"
    """Entries about what happened, without the text of a prompt or a document."""
    TRACE = "trace"
    """Prompts and answers from daily use."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredItem:
    """Something that a module stores, and that a time limit can end."""

    kind: DataKind
    id: str
    """The ID that the activity log uses for it, too."""
    name: str
    """What a person knows it by. It stays in the certificate, so never quote the content."""
    project_id: str | None
    since: datetime
    """When its time began to run. Say in the docs of your module what that is."""
    digest: str | None = None
    """SHA-256 of the content, so that whoever has a copy can prove what was deleted."""


class UnderHoldError(SecurityError):
    """Somebody tried to delete what a legal hold protects."""

    code = "security.under_hold_so_not_allowed"
    next_step = "Ask an admin. The holds are under Security, Time limits."


class StillInUseError(SecurityError):
    """A keeper raises this when something still needs an item, such as a live model. The app then
    shows it to a person, who decides."""

    code = "security.item_still_in_use"
    next_step = "Decide under Security, Time limits."


@runtime_checkable
class Keeper(Protocol):
    """Registered by a module that stores data, so that a time limit can end it.

    `security` knows the rules and the holds, and writes the certificate. The keeper knows its data."""

    @property
    def module(self) -> str: ...

    @property
    def kinds(self) -> Sequence[DataKind]: ...

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterable[StoredItem]:
        """The items of this project whose `since` is before the moment. None as the project means
        what belongs to no project. Leave out what is deleted already, and what still changes, such
        as a run that has not ended.

        Give them one by one, read in pages: the app deletes each one before it asks for the next,
        and stops early when it only shows what comes."""
        ...

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        """Delete it for good: rows, files, and what an index has of it. The app may have stopped in
        the middle, so a second call goes on, and nothing left to delete is not an error.

        Raises StillInUseError when something needs it, before anything is deleted. With
        `although_in_use`, a person has read that and decided to delete it all the same."""
        ...

    def left_of(self, item: StoredItem) -> Sequence[str]:
        """After the deletion: what can still be found of it, in plain sentences, for the certificate.
        Look again, do not guess. Empty when nothing is left."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class DeletedNow:
    """What one keeper did with one item."""

    item: StoredItem
    module: str
    """Empty when no part of the app can delete this kind of data."""
    deleted: bool
    left: tuple[str, ...] = ()
    """What can still be found of it, in plain sentences."""
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeletionResult:
    certificate_id: str | None
    """None when nobody could delete any of the items, so there is no certificate."""
    items: tuple[DeletedNow, ...]
    """In the order in which they went."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupsHold:
    """What backups can still hold of something that is deleted now."""

    says: str
    count: int | None
    """None: the app does not know."""
    until: datetime | None
    """When the last of them goes. None: nobody knows the day, and `says` tells why."""


@runtime_checkable
class Retention(Protocol):
    def register(self, keeper: Keeper) -> None:
        """Call this in `start()` of your `service.py`. A second one from the same module replaces
        the first."""
        ...

    def held_projects(self) -> Collection[str]:
        """The projects in which something is under a legal hold. A clean-up that goes over many
        projects at once leaves these out."""
        ...

    def refuse_held(self, *, project_id: str | None = None, object_id: str | None = None) -> None:
        """Raises UnderHoldError when a legal hold protects this object. With only a project, also when
        it protects anything in it. Call it before you delete files, because a file does not come back.

        The database refuses to delete documents, datasets, runs and versions under a hold by itself."""
        ...

    def delete_now(
        self, items: Sequence[StoredItem], *, why: str, although_in_use: bool = False
    ) -> DeletionResult:
        """Delete exactly these items, with every keeper of their kind, and write one certificate. For a
        person who has read what goes and confirmed it, so check their right before you call this.

        `why` stands in the certificate in place of a time limit, so never quote the content there.
        Raises UnderHoldError before anything is deleted when a legal hold protects one of them. An item
        that something still needs, or that fails, has a `problem`, and the others go on. With
        `although_in_use`, the person has read what needs them, too.

        After a stop in the middle, call it again with the same items. What is gone already stays gone."""
        ...

    def backups(self) -> BackupsHold:
        """What backups can still hold of something that is deleted now, and until when."""
        ...


# --------------------------------------------------------------------------- #
# The whole module
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupKey:
    """Opens a backup of the workspace on a computer that has never seen it."""

    recovery_key: Secret
    """Made for one backup, and unknown to everybody else. The user's own one stays as it is."""

    key_file: str
    """The text of a `workspace-key.json` that this recovery key opens."""

    own_key_file: str
    """The one that the workspace has now. It takes its place back after the restore, so that
    the recovery key of the user works there too."""


class OutsideRegionError(SecurityError):
    """Refused, and not moved to another place (NFR-12)."""

    code = "security.outside_region"
    status = 403
    title = "Outside the region of your organisation"
    next_step = "Choose a place in the region, or ask an admin of this app."


@runtime_checkable
class Residency(Protocol):
    """The regions in which the organisation keeps its data."""

    @property
    def regions(self) -> Sequence[str]:
        """Written as the clouds do, such as "eu-central-1" or "germanywestcentral". Empty: no limit."""
        ...

    def check(self, region: str | None, what: str) -> None:
        """May data go there? `what` begins the sentence of the error, such as "The queue “gpu-large”".

        Everything that goes through `egress` is checked there, by the address. Call this one only for a
        place without an address, before the work starts. A region that nobody knows (None) is refused too.
        Raises OutsideRegionError. Does nothing when there is no limit."""
        ...


@runtime_checkable
class Security(Protocol):
    @property
    def audit(self) -> Audit: ...

    @property
    def secrets(self) -> Secrets: ...

    @property
    def egress(self) -> Egress: ...

    @property
    def files(self) -> WorkspaceFiles: ...

    @property
    def scanner(self) -> FileScanner: ...

    @property
    def identity(self) -> Identity: ...

    @property
    def retention(self) -> Retention: ...

    @property
    def residency(self) -> Residency: ...

    def key_for_backup(self) -> BackupKey:
        """For the encrypted backup file of the app, and nothing else. Whoever has the answer can
        read the workspace. Raises `EncryptionMissingError`."""
        ...


__all__ = [
    "LOCAL_USER",
    "MASK",
    "THE_APP",
    "VAULT_REFERENCE",
    "Actor",
    "ActorKind",
    "Audit",
    "AuditCategory",
    "AuditCheck",
    "AuditDetailsError",
    "AuditEntry",
    "AuditFilter",
    "AuditHead",
    "AuditPage",
    "AuditResult",
    "AuditUnavailableError",
    "BackupKey",
    "DataKind",
    "DetailValue",
    "Details",
    "Directory",
    "DirectoryGroup",
    "Egress",
    "EgressConnection",
    "EgressPermit",
    "EgressPurpose",
    "EgressRefusal",
    "EgressRefusedError",
    "EgressRule",
    "EgressState",
    "EncryptionMissingError",
    "FileDamagedError",
    "FileScanner",
    "FileWriter",
    "Identity",
    "Keeper",
    "KeyFileDamagedError",
    "MalwareFoundError",
    "OpenConnection",
    "OutsideRegionError",
    "OwnWorkError",
    "Person",
    "PrivateFolder",
    "Residency",
    "Retention",
    "Right",
    "RightRequiredError",
    "ScanFailedError",
    "ScanReport",
    "Secret",
    "SecretInfo",
    "SecretNameError",
    "SecretNeedsEntryError",
    "SecretNotFoundError",
    "SecretNotInVaultError",
    "SecretState",
    "SecretStoreLockedError",
    "SecretStoreState",
    "SecretStoreStatus",
    "SecretStoreUnavailableError",
    "SecretTooLongError",
    "Secrets",
    "Security",
    "SecurityError",
    "ServerKeyLockedError",
    "StillInUseError",
    "StoredItem",
    "UnderHoldError",
    "VaultReferenceError",
    "VaultRefusedError",
    "VaultUnavailableError",
    "WorkspaceDamagedError",
    "WorkspaceFiles",
    "WorkspaceLock",
    "WorkspaceLockedError",
    "WrongRecoveryKeyError",
    "check_details",
    "check_object",
    "check_secret",
]
