"""A stand-in for the `security` module. It keeps everything in memory.

    from nx_engine.fakes.security import FakeSecurity

    security = FakeSecurity()
    security.audit.record("datasets.version_frozen", "dataset_version", version_id)
    assert security.audit.actions() == ["datasets.version_frozen"]

It is as strict as the real one: it refuses details that could hold text, it
allows no address until you call `allow`, and it never connects to another
computer. To test what your module does when security says no:

    security.audit.available = False                    changes are refused
    security.secrets.state = SecretStoreState.LOCKED    the store waits for the user
    security.secrets.lose(name)                         as after a move to a new computer
    security.egress.offline = True                      nothing gets out

Give `FakeEgress` a function to answer HTTP requests:

    security.egress.respond = lambda request: httpx.Response(200, json={"ok": True})

Nothing here protects anything. Never save a real secret with it.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import itertools
import json
import tempfile
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Self
from urllib.parse import urlsplit

from nx_engine.contracts.security import (
    LOCAL_USER,
    MASK,
    VAULT_REFERENCE,
    Actor,
    AuditCategory,
    AuditCheck,
    AuditEntry,
    AuditFilter,
    AuditHead,
    AuditPage,
    AuditResult,
    AuditUnavailableError,
    BackupKey,
    BackupsHold,
    DataKind,
    DeletedNow,
    DeletionResult,
    Details,
    Directory,
    DirectoryGroup,
    EgressConnection,
    EgressPermit,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    EgressRule,
    EgressState,
    FileDamagedError,
    Keeper,
    MalwareFoundError,
    OutsideRegionError,
    OwnWorkError,
    Person,
    Right,
    ScanReport,
    Secret,
    SecretInfo,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecretNotInVaultError,
    SecretState,
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
    StoredItem,
    UnderHoldError,
    UnsafeFileError,
    check_details,
    check_object,
    check_secret,
)
from nx_engine.core.ids import new_id

if TYPE_CHECKING:
    import httpx

IS_FAKE = True

SAMPLE_ADDRESS = "203.0.113.10"
"""Every name leads here. The range is reserved for documentation, so nothing answers."""

_NO_DIGEST = "0" * 64
_DEFAULT_PORTS = {"https": 443, "http": 80, "ssh": 22, "sftp": 22, "smtps": 465, "smtp": 587}


def _digest(entry: AuditEntry) -> str:
    fields = [
        entry.number, entry.id, entry.at.isoformat(), entry.actor.kind, entry.actor.name,
        entry.action, entry.category, entry.object_type, entry.object_id, entry.project_id,
        entry.result, sorted(entry.details.items()), entry.previous_digest,
    ]  # fmt: skip
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


class FakeIdentity:
    """Says that the local user is acting. A test for the team server puts another person into
    `acting`, for example to see that nobody approves their own work."""

    def __init__(self) -> None:
        self.acting = LOCAL_USER
        self.missing: set[Right] = set()
        """Rights that whoever is acting does not have. Like the local user, they have all."""
        self.known: dict[str, tuple[Person, frozenset[Right]]] = {}
        self.known_groups: list[DirectoryGroup] = []
        """The people of a team server, by their ID, with their rights in every project."""
        self.address: str | None = None

    def add(
        self, name: str, *rights: Right, email: str | None = None, shared: bool = False
    ) -> Person:
        """For your tests: somebody who has signed in to a team server."""
        person = Person(id=f"person-{name.lower()}", name=name, email=email, is_shared=shared)
        self.known[person.id] = person, frozenset(rights)
        return person

    def current(self) -> Actor:
        return self.acting

    def can(self, right: Right, project_id: str | None = None) -> bool:
        return right not in self.missing

    def check_not_own_work(self, made_by: Collection[str]) -> None:
        if self.acting.id and self.acting.id in made_by:
            raise OwnWorkError("You made this yourself, so another person has to approve it.")

    def whole_server(self, session: Any = None) -> AbstractContextManager[None]:
        return nullcontext()

    @contextmanager
    def acting_as(self, actor: Actor) -> Iterator[None]:
        before, self.acting = self.acting, actor
        try:
            yield
        finally:
            self.acting = before

    def people_with(self, right: Right, project_id: str | None = None) -> Sequence[Person]:
        return [person for person, rights in self.known.values() if right in rights]

    def person(self, person_id: str) -> Person | None:
        found = self.known.get(person_id)
        return found[0] if found else None

    def person_can(self, person_id: str, right: Right, project_id: str | None = None) -> bool:
        found = self.known.get(person_id)
        return found is not None and right in found[1]

    def login_directory(self) -> Directory | None:
        return FakeDirectory(self) if self.known else None

    def server_address(self) -> str | None:
        return self.address


class FakeDirectory:
    """Knows the people of `FakeIdentity.add`, and the groups that a test puts into `known_groups`."""

    def __init__(self, identity: FakeIdentity | None = None) -> None:
        self._identity = identity or FakeIdentity()

    def find(self, logins: Collection[str]) -> Mapping[str, str]:
        people = [person for person, _ in self._identity.known.values()]
        known = {it.email.lower(): it.name for it in people if it.email}
        groups = {key: it.name for it in self._identity.known_groups for key in (it.login, it.name)}
        found = {it: known.get(it.lower()) or groups.get(it) for it in logins}
        return {login: name for login, name in found.items() if name}

    def groups(self) -> Sequence[DirectoryGroup]:
        return sorted(self._identity.known_groups, key=lambda it: it.name.lower())


class FakeAudit:
    is_fake = True

    def __init__(self, identity: FakeIdentity | None = None) -> None:
        self._identity = identity or FakeIdentity()
        self.entries: list[AuditEntry] = []
        self.available = True
        self.missed_reads = 0

    def actions(self) -> list[str]:
        """For your tests: the actions in the order they were recorded."""
        return [entry.action for entry in self.entries]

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
        checked = check_details(action, details)
        check_object(object_type, object_id)
        if not self.available:
            raise AuditUnavailableError("The activity log cannot be written.")
        number = len(self.entries) + 1
        entry = AuditEntry(
            number=number,
            id=f"01900000-0000-7000-a000-{number:012d}",
            at=datetime.now(UTC),
            actor=actor or self._identity.current(),
            action=action,
            category=category,
            object_type=object_type,
            object_id=object_id,
            project_id=project_id,
            result=result,
            details=checked,
            previous_digest=self.entries[-1].digest if self.entries else _NO_DIGEST,
            digest="",
        )
        entry = replace(entry, digest=_digest(entry))
        self.entries.append(entry)
        return entry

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
        try:
            self.record(
                action,
                object_type,
                object_id,
                details,
                category=AuditCategory.DATA_READ,
                project_id=project_id,
                actor=actor,
            )
        except AuditUnavailableError:
            self.missed_reads += 1

    def search(
        self, filter: AuditFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> AuditPage:
        wanted = filter or AuditFilter()
        below = int(cursor) if cursor else len(self.entries) + 1
        found = [e for e in reversed(self.entries) if e.number < below and _matches(e, wanted)]
        page = found[: max(1, min(limit, 200))]
        more = len(found) > len(page)
        return AuditPage(entries=page, next_cursor=str(page[-1].number) if more else None)

    def head(self) -> AuditHead | None:
        if not self.entries:
            return None
        return AuditHead(number=self.entries[-1].number, digest=self.entries[-1].digest)

    def people(self, filter: AuditFilter | None = None) -> Sequence[Actor]:
        found: dict[tuple[str, str], Actor] = {}
        for entry in reversed(self.entries):
            if _matches(entry, filter or AuditFilter()):
                actor = entry.actor
                found.setdefault((actor.kind, actor.id or f"name:{actor.name}"), actor)
        return list(found.values())

    def verify(self, expected: AuditHead | None = None) -> AuditCheck:
        previous = _NO_DIGEST
        for number, entry in enumerate(self.entries, start=1):
            good = (
                entry.number == number
                and entry.previous_digest == previous
                and entry.digest == _digest(entry)
            )
            if not good:
                return self._damaged(number, "This entry was changed, removed or moved.")
            previous = entry.digest
        if expected is not None:
            held = self.entries[expected.number - 1 : expected.number]
            if not held or held[0].digest != expected.digest:
                return self._damaged(expected.number, "The log is not the one you exported.")
        return AuditCheck(intact=True, checked=len(self.entries), head=self.head())

    def _damaged(self, number: int, reason: str) -> AuditCheck:
        return AuditCheck(
            intact=False,
            checked=number,
            head=self.head(),
            first_damaged=number,
            reason=reason,
        )


def _matches(entry: AuditEntry, wanted: AuditFilter) -> bool:
    if wanted.text is not None:
        haystack = " ".join(
            [entry.action, entry.object_type, entry.object_id, *map(str, entry.details.values())]
        )
        if wanted.text.casefold() not in haystack.casefold():
            return False
    return (
        (not wanted.categories or entry.category in wanted.categories)
        and (not wanted.results or entry.result in wanted.results)
        and (wanted.action is None or entry.action == wanted.action)
        and (wanted.object_type is None or entry.object_type == wanted.object_type)
        and (wanted.object_id is None or entry.object_id == wanted.object_id)
        and (wanted.project_id is None or entry.project_id == wanted.project_id)
        and (wanted.since is None or entry.at >= wanted.since)
        and (wanted.until is None or entry.at < wanted.until)
    )


class FakeSecrets:
    is_fake = True

    def __init__(self) -> None:
        self.state = SecretStoreState.READY
        self._values: dict[str, Secret] = {}
        self._info: dict[str, SecretInfo] = {}
        self._seen: set[str] = set()
        self.vault: dict[str, str] = {}
        """For your tests: what the vault of the customer has, by reference."""

    def lose(self, name: str) -> None:
        """For your tests: the value is gone, as after a move to a new computer."""
        self._values.pop(name, None)
        self._info[name] = replace(self._info[name], state=SecretState.NEEDS_ENTRY)

    def put(
        self,
        name: str,
        value: str | Secret,
        *,
        label: str | None = None,
        screen_path: str | None = None,
        session_only: bool = False,
    ) -> SecretInfo:
        secret = check_secret(name, value)
        reference = secret.reveal() if secret.reveal().startswith(VAULT_REFERENCE) else None
        if reference:
            self._in_vault(reference)
        else:
            self._seen.add(secret.reveal())
        if not session_only and not reference:
            self._require_ready()
        saved = SecretState.SESSION_ONLY if session_only else SecretState.SAVED
        info = SecretInfo(
            name=name,
            label=label or name,
            state=SecretState.IN_VAULT if reference else saved,
            updated_at=datetime.now(UTC),
            screen_path=screen_path,
            reference=reference,
        )
        self._values[name] = secret
        self._info[name] = info
        return info

    def get(self, name: str) -> Secret:
        info = self._info.get(name)
        if info is None:
            raise SecretNotFoundError(f"There is no secret with the name {name}.")
        if info.reference:
            return self._in_vault(info.reference)
        if info.state is SecretState.SAVED and self.state is SecretStoreState.LOCKED:
            raise SecretStoreLockedError("The secret store is locked.")
        if name not in self._values:
            raise SecretNeedsEntryError(f"“{info.label}” is not on this computer.")
        return self._values[name]

    def _in_vault(self, reference: str) -> Secret:
        if reference not in self.vault:
            raise SecretNotInVaultError(f"The vault does not have {reference}.")
        self._seen.add(self.vault[reference])
        return Secret(self.vault[reference])

    def delete(self, name: str) -> None:
        self._values.pop(name, None)
        self._info.pop(name, None)

    def list(self) -> Sequence[SecretInfo]:
        return sorted(self._info.values(), key=lambda info: info.name)

    def status(self) -> SecretStoreStatus:
        reasons = {
            SecretStoreState.READY: None,
            SecretStoreState.LOCKED: "The secret store is locked.",
            SecretStoreState.UNAVAILABLE: "This computer has no secret store.",
        }
        return SecretStoreStatus(
            state=self.state, name="Sample store (saves nothing)", reason=reasons[self.state]
        )

    def mask(self, text: str) -> str:
        for value in sorted(self._seen, key=len, reverse=True):
            text = text.replace(value, MASK)
        return text

    def _require_ready(self) -> None:
        if self.state is SecretStoreState.LOCKED:
            raise SecretStoreLockedError("The secret store is locked.")
        if self.state is SecretStoreState.UNAVAILABLE:
            raise SecretStoreUnavailableError(
                "This computer has no secret store, so the secret was not saved."
            )


@dataclass(slots=True)
class _FakeConnection:
    permit: EgressPermit
    sent: int = 0
    received: int = 0

    def count(self, *, sent: int = 0, received: int = 0) -> None:
        self.sent += sent
        self.received += received


class FakeEgress:
    """Allows nothing until you call `allow`. It never leaves this computer: without
    `respond`, only a process on 127.0.0.1 is really called."""

    is_fake = True

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.respond = respond
        self.offline = False
        self.names: dict[str, Sequence[str]] = {}
        """Where a name leads, for example {"files.corp.example": ["10.0.0.5"]}."""
        self.connections: list[EgressConnection] = []
        self._rules: dict[str, EgressRule] = {}
        self._numbers = itertools.count(1)

    def allow(
        self,
        host: str,
        port: int,
        purpose: EgressPurpose,
        *,
        internal: bool = False,
        note: str = "",
    ) -> EgressRule:
        rule = EgressRule(
            id=f"01900000-0000-7000-b000-{next(self._numbers):012d}",
            purpose=purpose,
            host=host.lower(),
            port=port,
            internal=internal,
            note=note,
            added_at=datetime.now(UTC),
        )
        self._rules[rule.id] = rule
        return rule

    def take_back(self, rule_id: str) -> None:
        self._rules.pop(rule_id, None)

    def rules(self) -> Sequence[EgressRule]:
        return list(self._rules.values())

    def check(self, url: str, purpose: EgressPurpose) -> EgressPermit:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            port = parts.port or _DEFAULT_PORTS.get(parts.scheme, 0)
        except ValueError:
            host, port = "", 0
        if not host or not port:
            raise self._refuse(purpose, host, port, EgressRefusal.BAD_ADDRESS)
        if not isinstance(purpose, EgressPurpose) or purpose is EgressPurpose.NOT_DECLARED:
            raise self._refuse(EgressPurpose.NOT_DECLARED, host, port, EgressRefusal.NOT_ALLOWED)

        addresses = self._look_up(host)
        rule_id = None
        if purpose is EgressPurpose.LOCAL_PROCESS:
            if host not in {"127.0.0.1", "::1"}:
                raise self._refuse(purpose, host, port, EgressRefusal.NOT_ALLOWED)
        else:
            if self.offline:
                raise self._refuse(purpose, host, port, EgressRefusal.OFFLINE_MODE)
            rule = next((r for r in self._rules.values() if _covers(r, host, port, purpose)), None)
            if rule is None:
                raise self._refuse(purpose, host, port, EgressRefusal.NOT_ALLOWED)
            inside = [_is_internal(a) for a in addresses]
            if any(inside) and not rule.internal:
                raise self._refuse(purpose, host, port, EgressRefusal.INTERNAL_ADDRESS)
            if parts.scheme == "http" and not all(inside):
                raise self._refuse(purpose, host, port, EgressRefusal.NOT_ENCRYPTED)
            rule_id = rule.id
        return EgressPermit(
            purpose=purpose,
            scheme=parts.scheme,
            host=host,
            port=port,
            addresses=addresses,
            rule_id=rule_id,
        )

    def client(self, purpose: EgressPurpose, **options: Any) -> httpx.Client:
        import httpx

        egress = self

        class Transport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                permit = egress.check(str(request.url), purpose)
                sent = len(request.read())
                response = egress._answer(request, permit)
                if response is None:
                    with httpx.HTTPTransport() as real:
                        answer = real.handle_request(request)
                        content = answer.read()
                    response = httpx.Response(
                        answer.status_code, headers=_plain(answer.headers), content=content
                    )
                egress._note(permit, sent, response)
                return response

        return httpx.Client(transport=Transport(), trust_env=False, **_allowed(options))

    def async_client(self, purpose: EgressPurpose, **options: Any) -> httpx.AsyncClient:
        import httpx

        egress = self

        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                permit = egress.check(str(request.url), purpose)
                sent = len(await request.aread())
                response = egress._answer(request, permit)
                if response is None:
                    async with httpx.AsyncHTTPTransport() as real:
                        answer = await real.handle_async_request(request)
                        content = await answer.aread()
                    response = httpx.Response(
                        answer.status_code, headers=_plain(answer.headers), content=content
                    )
                egress._note(permit, sent, response)
                return response

        return httpx.AsyncClient(transport=Transport(), trust_env=False, **_allowed(options))

    def connection(
        self, url: str, purpose: EgressPurpose
    ) -> AbstractContextManager[_FakeConnection]:
        @contextmanager
        def opened() -> Iterator[_FakeConnection]:
            connection = _FakeConnection(self.check(url, purpose))
            state = EgressState.FAILED
            started = datetime.now(UTC)
            try:
                yield connection
                state = EgressState.DONE
            finally:
                self._add(
                    connection.permit, state, connection.sent, connection.received, started=started
                )

        return opened()

    def worker_environment(self) -> Mapping[str, str]:
        return {"DO_NOT_TRACK": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_OFFLINE": "1"}

    # -- helpers ----------------------------------------------------------- #

    def _look_up(self, host: str) -> Sequence[str]:
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        if host == "localhost":
            return ["127.0.0.1"]
        return list(self.names.get(host, [SAMPLE_ADDRESS]))

    def _answer(self, request: httpx.Request, permit: EgressPermit) -> httpx.Response | None:
        """The sample answer, or None when a process on this computer should answer."""
        if self.respond is not None:
            return self.respond(request)
        if all(ipaddress.ip_address(a).is_loopback for a in permit.addresses):
            return None
        raise self._refuse(
            permit.purpose,
            permit.host,
            permit.port,
            EgressRefusal.CHECK_FAILED,
            "This is the fake, and it never connects to another computer. Set `respond`.",
        )

    def _note(self, permit: EgressPermit, sent: int, response: httpx.Response) -> None:
        received = len(response.content) if hasattr(response, "_content") else 0
        self._add(permit, EgressState.DONE, sent, received)

    def _add(
        self,
        permit: EgressPermit,
        state: EgressState,
        sent: int,
        received: int,
        *,
        started: datetime | None = None,
    ) -> None:
        now = datetime.now(UTC)
        self.connections.append(
            EgressConnection(
                id=f"01900000-0000-7000-c000-{next(self._numbers):012d}",
                purpose=permit.purpose,
                host=permit.host,
                port=permit.port,
                started_at=started or now,
                ended_at=now,
                state=state,
                bytes_sent=sent,
                bytes_received=received,
            )
        )

    def _refuse(
        self,
        purpose: EgressPurpose,
        host: str,
        port: int,
        refusal: EgressRefusal,
        detail: str | None = None,
    ) -> EgressRefusedError:
        now = datetime.now(UTC)
        self.connections.append(
            EgressConnection(
                id=f"01900000-0000-7000-c000-{next(self._numbers):012d}",
                purpose=purpose,
                host=host,
                port=port,
                started_at=now,
                ended_at=now,
                state=EgressState.REFUSED,
                refusal=refusal,
            )
        )
        nobody = {EgressPurpose.LOCAL_PROCESS, EgressPurpose.NOT_DECLARED}
        can_be_allowed = purpose not in nobody and refusal in {
            EgressRefusal.NOT_ALLOWED,
            EgressRefusal.INTERNAL_ADDRESS,
        }
        return EgressRefusedError(
            detail or f"The app may not connect to {host or 'this address'} ({refusal}).",
            refusal=refusal,
            purpose=purpose,
            host=host or None,
            port=port or None,
            can_be_allowed=can_be_allowed,
        )


def _allowed(options: Mapping[str, Any]) -> dict[str, Any]:
    owned = {"transport", "mounts", "proxy", "verify", "trust_env", "cert"} & options.keys()
    if owned:
        raise TypeError(f"The security module sets this itself: {', '.join(sorted(owned))}")
    return dict(options)


def _plain(headers: httpx.Headers) -> dict[str, str]:
    """The content was already unpacked, so these no longer fit."""
    dropped = {"content-encoding", "content-length", "transfer-encoding"}
    return {k: v for k, v in headers.items() if k.lower() not in dropped}


def _is_internal(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return not ip.is_global and address != SAMPLE_ADDRESS


def _covers(rule: EgressRule, host: str, port: int, purpose: EgressPurpose) -> bool:
    if rule.purpose is not purpose or rule.port != port:
        return False
    if rule.host.startswith("*."):
        return host.endswith(rule.host[1:])
    return host == rule.host


class FakeWorkspaceFiles:
    """Keeps the content readable, with a mark at the start and the name at the end. It
    finds the same mistakes as the real one: no `finish`, a cut file, another name."""

    is_fake = True

    def __init__(self, project_id: str = "") -> None:
        self._project_id = project_id

    def for_project(self, project_id: str) -> FakeWorkspaceFiles:
        return FakeWorkspaceFiles(project_id)

    def writer(self, target: BinaryIO) -> _FakeWriter:
        return _FakeWriter(target, self._project_id)

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        with source:
            content = source.read()
        end = _end(self._project_id + name)
        if not content.startswith(_NOT_ENCRYPTED) or not content.endswith(end):
            raise FileDamagedError(
                "A stored file was changed, cut off or mixed up with another one."
            )
        return io.BytesIO(content[len(_NOT_ENCRYPTED) : -len(end)])

    def private_folder(self) -> FakePrivateFolder:
        return FakePrivateFolder()

    def lock_folder(self, folder: Path) -> None:
        for file in [path for path in folder.rglob("*") if path.is_file()]:
            if file.suffix != ".locked":
                content = _NOT_ENCRYPTED + file.read_bytes() + _end(self._project_id + file.name)
                file.with_name(f"{file.name}.locked").write_bytes(content)
                file.unlink()

    def unlock_folder(self, folder: Path) -> None:
        for locked in folder.rglob("*.locked"):
            file = locked.with_suffix("")
            with self.reader(locked.open("rb"), file.name) as source:
                file.write_bytes(source.read())
            locked.unlink()


class _FakeWriter:
    def __init__(self, target: BinaryIO, project_id: str) -> None:
        self._target = target
        self._project_id = project_id
        target.write(_NOT_ENCRYPTED)

    def write(self, data: Any, /) -> int:
        self._target.write(data)
        return memoryview(data).nbytes

    def finish(self, name: str) -> None:
        self._target.write(_end(self._project_id + name))


class FakePrivateFolder:
    def __init__(self) -> None:
        self._folder = tempfile.TemporaryDirectory(prefix="nx-")
        self.path = Path(self._folder.name)

    def close(self) -> None:
        self._folder.cleanup()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()


_NOT_ENCRYPTED = b"MADE-UP ENCRYPTION, READABLE\n"


def _end(name: str) -> bytes:
    return f"\nEND OF {name}".encode()


class FakeFileScanner:
    """Lets the kinds of files through that a model needs, by their names. Put a name into
    `malware`, and that file is refused as if an antivirus program had found something."""

    _GOOD = (".safetensors", ".json", ".txt", ".md", ".jinja", ".model")

    def __init__(self) -> None:
        self.malware: set[str] = set()
        self.antivirus: str | None = "Made-up antivirus program"
        self.checked: list[str] = []

    def check(self, files: Mapping[str, Path]) -> ScanReport:
        self.checked += files
        for name in files:
            if name in self.malware:
                raise MalwareFoundError(name, "Made-up malware", str(self.antivirus))
            if not name.endswith(self._GOOD):
                raise UnsafeFileError(f"“{name}” is not a kind of file that the app takes in.")
        return ScanReport(files=len(files), antivirus=self.antivirus)


class FakeRetention:
    """Remembers the keepers, and holds what a test puts into `holds`:

        security.retention.holds["the ID of a document"] = "the ID of its project"
        security.retention.holds["the ID of a project"] = "the ID of a project"

    To see that your keeper deletes everything, call it as the app does:

        for item in keeper.older_than(DataKind.DATASET, moment, project_id=project_id):
            keeper.delete(item)
            assert not keeper.left_of(item)
    """

    def __init__(self) -> None:
        self.keepers: dict[str, Keeper] = {}
        self.holds: dict[str, str] = {}

    def register(self, keeper: Keeper) -> None:
        self.keepers[keeper.module] = keeper

    def held_projects(self) -> Collection[str]:
        return frozenset(self.holds.values())

    def refuse_held(self, *, project_id: str | None = None, object_id: str | None = None) -> None:
        in_project = object_id is None and project_id in self.holds.values()
        if in_project or project_id in self.holds or object_id in self.holds:
            raise UnderHoldError("A legal hold protects this, so nobody can delete it.")

    def delete_now(
        self, items: Sequence[StoredItem], *, why: str, although_in_use: bool = False
    ) -> DeletionResult:
        for item in items:
            self.refuse_held(project_id=item.project_id, object_id=item.id)
        done = list[DeletedNow]()
        for item in sorted(items, key=lambda it: list(DataKind).index(it.kind)):
            keepers = [it for it in self.keepers.values() if item.kind in it.kinds]
            done += [self._delete(it, item, although_in_use) for it in keepers] or [
                DeletedNow(item=item, module="", deleted=False, problem="Nobody can delete this.")
            ]
        some = any(it.module for it in done)
        return DeletionResult(certificate_id=new_id() if some else None, items=tuple(done))

    @staticmethod
    def _delete(keeper: Keeper, item: StoredItem, although_in_use: bool) -> DeletedNow:
        try:
            keeper.delete(item, although_in_use=although_in_use)
        except Exception as error:  # one item that fails does not stop the others
            problem = getattr(error, "detail", None) or "An unexpected error."
            return DeletedNow(item=item, module=keeper.module, deleted=False, problem=problem)
        left = tuple(keeper.left_of(item))
        return DeletedNow(item=item, module=keeper.module, deleted=True, left=left)

    def backups(self) -> BackupsHold:
        return BackupsHold(says="A made-up copy can still hold it.", count=1, until=None)


class FakeResidency:
    """No limit until you set `regions`."""

    is_fake = True

    def __init__(self) -> None:
        self.regions: Sequence[str] = ()

    def check(self, region: str | None, what: str) -> None:
        if self.regions and region not in self.regions:
            raise OutsideRegionError(f"{what} is in {region or 'a region that nobody has named'}.")


class FakeSecurity:
    is_fake = True

    def __init__(self) -> None:
        self.identity = FakeIdentity()
        self.audit = FakeAudit(self.identity)
        self.secrets = FakeSecrets()
        self.egress = FakeEgress()
        self.files = FakeWorkspaceFiles()
        self.scanner = FakeFileScanner()
        self.retention = FakeRetention()
        self.residency = FakeResidency()

    def key_for_backup(self) -> BackupKey:
        return BackupKey(
            recovery_key=Secret("MADE-UP-RECOVERY-KEY"),
            key_file='{"about": "A made-up key file for one backup"}',
            own_key_file='{"about": "The made-up key file of the workspace"}',
        )


__all__ = [
    "IS_FAKE",
    "SAMPLE_ADDRESS",
    "FakeAudit",
    "FakeEgress",
    "FakeFileScanner",
    "FakeIdentity",
    "FakePrivateFolder",
    "FakeResidency",
    "FakeRetention",
    "FakeSecrets",
    "FakeSecurity",
    "FakeWorkspaceFiles",
]
