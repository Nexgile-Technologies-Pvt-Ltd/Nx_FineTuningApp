"""Signs versions, and checks the signature before each load (REG-8).

Every version that may be loaded has a signature of this workspace over the digests of its
files, of its base model and of its record. A version from outside gets one only after the
user decided to accept it, and the signature then says so.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts import security as sec
from nx_engine.contracts.registry import (
    BaseModel,
    KeyNotTrustedError,
    KeyState,
    LoadRefusedError,
    RegistryError,
    SecretStoreLockedError,
    SignatureInvalidError,
    SignatureMissingError,
    SignedBy,
    Version,
    VersionFile,
    VersionOrigin,
)
from nx_engine.core.types import utc_now
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.models import KeyRow, SignatureRow, StatementRow
from nx_engine.modules.registry.ports import Clock, OpenSession

_log = logging.getLogger(__name__)

_KEYS_SCREEN = "/registry/keys"


class SigningKeyMissingError(RegistryError):
    """There is a key in the records, but its private part is not on this computer."""

    code = "registry.signing_key_missing"
    status = 409
    next_step = (
        "Make a new key in Registry, Keys. What was signed with the old key can still be checked."
    )


class NoSecretStoreError(RegistryError):
    code = "registry.no_secret_store"
    status = 409
    next_step = (
        "Set up a secret store, or make a key for this session only. After a restart, new "
        "versions then need a new key."
    )


class KeyNotFoundError(RegistryError):
    code = "registry.key_not_found"
    status = 404
    next_step = "Go back to the list of keys and choose one that is there."


class CannotSignError(RegistryError):
    """This version cannot get a signature in this way."""

    code = "registry.cannot_sign"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Key:
    id: str
    public_key: str
    label: str
    state: KeyState
    is_own: bool
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None
    on_this_computer: bool = False
    """The private part is in the secret store, so it can sign."""

    @property
    def fingerprint(self) -> str:
        return crypto.fingerprint(self.id)


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedStatement:
    """A signature that travels with an export, so that another workspace can check it."""

    statement: str
    signature: str
    public_key: str

    @property
    def key_id(self) -> str:
        return crypto.key_id(self.public_key)

    def content(self) -> Mapping[str, object]:
        data = json.loads(self.statement)
        if not isinstance(data, dict):
            raise ValueError("a statement is a JSON object")
        return data


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckedSignature:
    signed_by: SignedBy
    key_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Seal:
    """Signs with the active key. It does not show the private part."""

    key_id: str
    public_key: str
    sign: Callable[[str, str], str]
    """Gets the purpose and the statement, and gives the signature."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SignatureInfo:
    """What a person sees about the signature of a version. It says nothing about its worth."""

    key_id: str
    """The key that the version came with, or the key of this workspace."""
    signed_by: SignedBy | None = None
    """``None`` while the user has not confirmed the key that the version came with."""
    signed_at: datetime | None = None
    reason: str | None = None
    is_trusted: bool = False
    """Its key is trusted, but this workspace could not sign yet. The user signs it by hand."""

    @property
    def fingerprint(self) -> str:
        return crypto.fingerprint(self.key_id)


type LoadVersion = Callable[[Session, str], Version]


class Signer:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        secrets: sec.Secrets,
        audit: sec.Audit,
        who: Callable[[], sec.Actor],
        load_version: LoadVersion,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._secrets = secrets
        self._audit = audit
        self._who = who
        self._load_version = load_version
        self._clock = clock

    # Keys

    def list_keys(self) -> tuple[Key, ...]:
        with self._read() as session:
            rows = session.scalars(select(KeyRow).order_by(KeyRow.created_at, KeyRow.id)).all()
            present = {
                info.name
                for info in self._secrets.list()
                if info.state is not sec.SecretState.NEEDS_ENTRY
            }
            return tuple(_key(row, _secret_name(row.id) in present) for row in rows)

    def create_key(
        self, *, reason: str, session_only: bool = False, actor: sec.Actor | None = None
    ) -> Key:
        """Makes a new signing key. The one before it stays, to check old signatures."""
        private = crypto.new_private_key()
        public = crypto.public_key(private)
        identifier = crypto.key_id(public)
        self._store(identifier, private, session_only=session_only)
        try:
            with self._session() as session:
                for old in _own(session, KeyState.ACTIVE):
                    old.state = KeyState.OLD
                row = KeyRow(
                    id=identifier,
                    public_key=public,
                    label="This workspace",
                    is_own=True,
                    state=KeyState.ACTIVE,
                    created_at=self._clock(),
                )
                session.add(row)
                session.flush()
                self._audit.record(
                    "registry.key_created",
                    "signing_key",
                    identifier,
                    {"reason": reason[:300], "session_only": session_only},
                    category=sec.AuditCategory.SECURITY,
                    actor=actor,
                    session=session,
                )
                return _key(row, True)
        except BaseException:
            self._secrets.delete(_secret_name(identifier))
            raise

    def decide_key(
        self,
        key_id: str,
        *,
        trust: bool,
        label: str | None = None,
        reason: str,
        actor: sec.Actor | None = None,
    ) -> Key:
        """The user says whether the key of another workspace is trusted. Versions that
        came with a signature of a key that is now trusted can be loaded from then on."""
        who = actor or self._who()
        with self._session() as session:
            row = _find_key(session, key_id)
            if row.is_own:
                raise CannotSignError(
                    "This is a key of this workspace, so there is nothing to confirm.",
                    next_step="To stop using it, make a new key.",
                )
            row.state = KeyState.TRUSTED if trust else KeyState.REFUSED
            row.label = label or row.label
            row.decided_at = self._clock()
            row.decided_by = who.name
            session.flush()
            self._audit.record(
                "registry.key_trusted" if trust else "registry.key_refused",
                "signing_key",
                key_id,
                {"reason": reason[:300], "label": row.label[:300]},
                category=sec.AuditCategory.SECURITY,
                actor=who,
                session=session,
            )
            key = _key(row, False)
            waiting = list(
                session.scalars(select(StatementRow).where(StatementRow.key_id == key_id))
            )
        if trust:
            for statement in waiting:
                if self.newest_signature(statement.version_id) is None:
                    self._sign(
                        statement.version_id,
                        SignedBy.TRUSTED_KEY,
                        source_key_id=key_id,
                        reason=reason,
                        actor=who,
                    )
        return key

    # Sign

    def sign_own(self, version_id: str, *, reason: str, actor: sec.Actor | None = None) -> None:
        """For a version that was made in this workspace: after its run, or later by hand
        when it was made before signatures existed. Also for an import with a valid signature
        of a trusted key, when the signing key was not there at the import."""
        with self._read() as session:
            version = self._load_version(session, version_id)
            source = _trusted_source(session, version_id)
        if version.origin is VersionOrigin.BUILD:
            self._sign_build(version, reason, actor)
            return
        if version.origin is VersionOrigin.IMPORT and source is not None:
            self._sign(
                version_id, SignedBy.TRUSTED_KEY, source_key_id=source, reason=reason, actor=actor
            )
            return
        if version.origin is VersionOrigin.IMPORT:
            raise CannotSignError(
                f"{version.name} came from outside, so it is not signed as your own work.",
                next_step="Check where it came from, then accept it as an import.",
            )
        self._sign(version_id, SignedBy.THIS_WORKSPACE, reason=reason, actor=actor)

    def _sign_build(self, version: Version, reason: str, actor: sec.Actor | None) -> None:
        """A build is worth as much as its original. So it needs a valid signature there, and when
        the key behind that is not trusted any more, the build is not either."""
        with self._read() as session:
            original = self._load_version(session, version.parent_version_id or "")
        checked = self.check(original)
        with self._read() as session:
            newest = _newest(session, original.id)
            source = newest.source_key_id if newest is not None else None
        self._sign(version.id, checked.signed_by, source_key_id=source, reason=reason, actor=actor)

    def receive(self, version_id: str, received: SignedStatement) -> None:
        """Keeps the signature that came with an import. When its key is trusted already,
        the version can be loaded at once, or after the user signs it when the signing key of
        this workspace is not there now. Raises SignatureInvalidError."""
        with self._session() as session:
            version = self._load_version(session, version_id)
            check_received_files(version.base, version.files, received)
            row = session.get(KeyRow, received.key_id)
            if row is None:
                row = KeyRow(
                    id=received.key_id,
                    public_key=received.public_key,
                    label="Came with an import",
                    is_own=False,
                    state=KeyState.UNKNOWN,
                    created_at=self._clock(),
                )
                session.add(row)
            session.merge(
                StatementRow(
                    version_id=version_id,
                    key_id=received.key_id,
                    statement=received.statement,
                    signature=received.signature,
                )
            )
            session.flush()
            trusted = _is_trusted(row)
        if not trusted:
            return
        try:
            self._sign(
                version_id,
                SignedBy.TRUSTED_KEY,
                source_key_id=received.key_id,
                reason="The import has a valid signature of a trusted key.",
                actor=sec.THE_APP,
            )
        except (SigningKeyMissingError, SecretStoreLockedError) as error:
            _log.warning("The import %s is not signed yet: %s", version_id, error.code)

    def accept_import(
        self, version_id: str, *, reason: str, actor: sec.Actor | None = None
    ) -> None:
        """The user takes the risk for a version without a signature that we know."""
        if not reason.strip():
            raise CannotSignError(
                "Accepting a version from outside needs a reason.",
                next_step="Write where it came from and why you trust it.",
            )
        with self._read() as session:
            version = self._load_version(session, version_id)
        if version.origin is not VersionOrigin.IMPORT:
            raise CannotSignError(
                f"{version.name} was made here, so it is not an import.",
                next_step="Sign it as your own version.",
            )
        self._sign(version_id, SignedBy.NOT_SIGNED_BY_YOU, reason=reason, actor=actor)

    def _sign(
        self,
        version_id: str,
        signed_by: SignedBy,
        *,
        reason: str,
        source_key_id: str | None = None,
        actor: sec.Actor | None = None,
    ) -> None:
        identifier, private = self._private_key()
        with self._session() as session:
            version = self._load_version(session, version_id)
            at = self._clock()
            statement = crypto.canonical(
                {
                    **describe(version),
                    "schema": crypto.VERSION_STATEMENT,
                    "signed_by": signed_by.value,
                    "source_key_id": source_key_id,
                    "signed_at": at.isoformat(),
                }
            )
            session.add(
                SignatureRow(
                    version_id=version_id,
                    key_id=identifier,
                    source_key_id=source_key_id,
                    signed_by=signed_by,
                    statement=statement,
                    signature=crypto.sign(private, crypto.VERSION_STATEMENT, statement),
                    reason=reason,
                    signed_at=at,
                )
            )
            session.flush()
            self._audit.record(
                "registry.version_signed",
                "model_version",
                version_id,
                {
                    "number": version.number,
                    "signed_by": signed_by.value,
                    "key_id": identifier,
                    "source_key_id": source_key_id,
                    "reason": " ".join(reason.split())[:300],
                },
                category=sec.AuditCategory.SECURITY,
                project_id=version.project_id,
                actor=actor,
                session=session,
            )

    # Check

    def newest_signature(self, version_id: str) -> SignedStatement | None:
        """The signature of this workspace, as an export needs it."""
        with self._read() as session:
            row = _newest(session, version_id)
            if row is None:
                return None
            return SignedStatement(
                statement=row.statement,
                signature=row.signature,
                public_key=_find_key(session, row.key_id).public_key,
            )

    def info(self, version_id: str) -> SignatureInfo | None:
        with self._read() as session:
            row = _newest(session, version_id)
            if row is not None:
                return SignatureInfo(
                    key_id=row.source_key_id or row.key_id,
                    signed_by=SignedBy(row.signed_by),
                    signed_at=row.signed_at,
                    reason=row.reason,
                )
            received = session.get(StatementRow, version_id)
            if received is None:
                return None
            return SignatureInfo(
                key_id=received.key_id,
                is_trusted=_trusted_source(session, version_id) is not None,
            )

    def is_received(self, version_id: str) -> bool:
        with self._read() as session:
            return session.get(StatementRow, version_id) is not None

    def is_signed(self, session: Session, version_id: str) -> bool:
        """Whether there is a signature at all. It says nothing about its worth."""
        return _newest(session, version_id) is not None

    def check(self, version: Version) -> CheckedSignature:
        """Raises when the version has no valid signature of this workspace. There is no
        result that means "could not check"."""
        with self._read() as session:
            row = _newest(session, version.id)
            if row is None:
                raise self._unsigned(session, version)
            key = session.get(KeyRow, row.key_id)
            public = key.public_key if key is not None and key.is_own else None
            identifier, statement, signature = row.key_id, row.statement, row.signature
            source = session.get(KeyRow, row.source_key_id) if row.source_key_id else None
            source_id = source.id if source is not None and _is_trusted(source) else None
            active = next(((k.id, k.public_key) for k in _own(session, KeyState.ACTIVE)), None)
        # The secret store may ask the user something, so no transaction is open here.
        self._check_anchor(active)
        if public is None or crypto.key_id(public) != identifier:
            raise SignatureInvalidError(
                f"{version.name} is signed with a key that does not belong to this workspace."
            )
        if not crypto.is_valid(public, crypto.VERSION_STATEMENT, statement, signature):
            raise SignatureInvalidError(f"The signature of {version.name} is not valid.")
        signed = json.loads(statement)
        for part, value in describe(version).items():
            if signed.get(part) != value:
                raise SignatureInvalidError(
                    f"The {_PART_NAMES[part]} of {version.name} changed after it was signed."
                )
        signed_by = SignedBy(signed["signed_by"])
        if signed_by is SignedBy.TRUSTED_KEY and signed["source_key_id"] != source_id:
            raise KeyNotTrustedError(
                f"{version.name} was signed in another workspace, and the key of that "
                "workspace is not trusted any more."
            )
        return CheckedSignature(signed_by=signed_by, key_id=identifier)

    def _check_anchor(self, active: tuple[str, str] | None) -> None:
        """The records name the key of this workspace, and the secret store holds it. When
        both are here they must agree, so that nobody can put another key and new signatures
        into the records. After a move to a new computer the store has no key yet. The old
        signatures are then checked against the records alone."""
        if active is None:
            raise SignatureInvalidError("This workspace has no signing key any more.")
        identifier, public = active
        locked = "The secret store of this computer is locked, so the signature cannot be checked."
        if self._secrets.status().state is sec.SecretStoreState.LOCKED:
            raise SecretStoreLockedError(locked)
        try:
            private = self._secrets.get(_secret_name(identifier)).reveal()
        except (sec.SecretNotFoundError, sec.SecretNeedsEntryError):
            return
        except sec.SecretStoreLockedError as error:
            raise SecretStoreLockedError(locked) from error
        if crypto.public_key(private) != public:
            raise SignatureInvalidError(
                "The signing key in the records of this workspace is not the one in the secret "
                "store of this computer."
            )

    def _unsigned(self, session: Session, version: Version) -> LoadRefusedError:
        received = session.get(StatementRow, version.id)
        if _trusted_source(session, version.id) is not None:
            return SignatureMissingError(
                f"{version.name} came with a valid signature, but it is not signed here yet.",
                next_step="Open the version and sign it once.",
            )
        if received is not None:
            name = crypto.fingerprint(received.key_id)
            return KeyNotTrustedError(
                f"{version.name} was signed in another workspace, with the key {name}. "
                "You have not confirmed this key."
            )
        if version.origin is VersionOrigin.IMPORT:
            return SignatureMissingError(
                f"{version.name} came from outside and is not signed by you.",
                next_step="Check where it came from. Then accept it with a reason, or retire it.",
            )
        return SignatureMissingError(
            f"{version.name} has no signature.",
            next_step="If you made it here, open the version and sign it once.",
        )

    # Other statements

    def seal(self) -> Seal:
        """The active key, to sign something else than a version. Raises SigningKeyMissingError
        or SecretStoreLockedError. The secret store may ask the user something, so call it
        while no session is open."""
        identifier, private = self._private_key()
        return Seal(
            key_id=identifier,
            public_key=crypto.public_key(private),
            sign=lambda purpose, statement: crypto.sign(private, purpose, statement),
        )

    def is_own_key(self, key_id: str) -> bool:
        """A key that this workspace signs with, or signed with before."""
        with self._read() as session:
            key = session.get(KeyRow, key_id)
            return key is not None and key.is_own

    # The private key

    def _private_key(self) -> tuple[str, str]:
        """The active key. The first one is made by itself. A lost one never is, because
        the user has to know that the key changed."""
        with self._read() as session:
            active = next(iter(_own(session, KeyState.ACTIVE)), None)
            identifier = None if active is None else active.id
        if identifier is None:
            identifier = self.create_key(
                reason="The first key of this workspace.", actor=sec.THE_APP
            ).id
        try:
            return identifier, self._secrets.get(_secret_name(identifier)).reveal()
        except (sec.SecretNotFoundError, sec.SecretNeedsEntryError) as error:
            raise SigningKeyMissingError(
                "The signing key of this workspace is not on this computer."
            ) from error
        except sec.SecretStoreLockedError as error:
            raise SecretStoreLockedError(
                "The secret store of this computer is locked, so nothing can be signed."
            ) from error

    def _store(self, identifier: str, private: str, *, session_only: bool) -> None:
        try:
            self._secrets.put(
                _secret_name(identifier),
                private,
                label="Signing key of this workspace",
                screen_path=_KEYS_SCREEN,
                session_only=session_only,
            )
        except sec.SecretStoreLockedError as error:
            raise SecretStoreLockedError(
                "The secret store of this computer is locked, so the key cannot be saved."
            ) from error
        except sec.SecretStoreUnavailableError as error:
            raise NoSecretStoreError(
                "This computer has no safe place for the signing key, so it was not saved."
            ) from error


_PART_NAMES = {"base": "base model", "files": "list of files", "record": "record"}


def describe(version: Version) -> dict[str, object]:
    """What a signature covers. Nothing in it changes after the registration."""
    return {
        "base": _describe_base(version.base),
        "files": _describe_files(version.files),
        "record": {
            "version_id": version.id,
            "line_id": version.line_id,
            "number": version.number,
            "run_id": version.run_id,
            "origin": version.origin.value,
            "method": version.method.value,
            "datasets": [
                {"id": d.dataset_version_id, "digest": d.digest, "role": d.role.value}
                for d in version.datasets
            ],
            "teachers": [
                {"model_id": t.model_id, "terms_version": t.terms_version} for t in version.teachers
            ],
            "parent_version_id": version.parent_version_id,
            "owner_name": version.owner_name,
            "licence": version.base.licence,
            "precision": version.precision,
            "settings": dict(version.settings),
            "trained_at": None if version.trained_at is None else version.trained_at.isoformat(),
            "note": version.note,
        },
    }


def _describe_base(base: BaseModel) -> dict[str, str]:
    return {"model_id": base.model_id, "revision": base.revision, "digest": base.digest}


def _describe_files(files: Sequence[VersionFile]) -> list[dict[str, object]]:
    return [
        {"name": f.name, "digest": f.digest, "size": f.size_bytes, "role": f.role.value}
        for f in sorted(files, key=lambda f: f.name)
    ]


def check_received_files(
    base: BaseModel, files: Sequence[VersionFile], received: SignedStatement
) -> None:
    """The signature that came with an import is valid, and it is about these files."""
    if not crypto.is_valid(
        received.public_key, crypto.VERSION_STATEMENT, received.statement, received.signature
    ):
        raise SignatureInvalidError("The signature that came with this import is not valid.")
    try:
        signed = received.content()
    except ValueError as error:
        raise SignatureInvalidError("The signed statement cannot be read.") from error
    if signed.get("base") != _describe_base(base):
        raise SignatureInvalidError("The base model of this import is not the one that was signed.")
    if signed.get("files") != _describe_files(files):
        raise SignatureInvalidError("The files of this import are not the ones that were signed.")


def _secret_name(key_id: str) -> str:
    return f"registry/signing/{key_id}"


def _own(session: Session, state: KeyState) -> list[KeyRow]:
    query = select(KeyRow).where(KeyRow.is_own.is_(True), KeyRow.state == state)
    return list(session.scalars(query))


def _trusted_source(session: Session, version_id: str) -> str | None:
    """The key that signed an import, when the user trusts it."""
    received = session.get(StatementRow, version_id)
    key = None if received is None else session.get(KeyRow, received.key_id)
    return key.id if key is not None and _is_trusted(key) else None


def _is_trusted(key: KeyRow) -> bool:
    return key.is_own or key.state == KeyState.TRUSTED


def _find_key(session: Session, key_id: str) -> KeyRow:
    row = session.get(KeyRow, key_id)
    if row is None:
        raise KeyNotFoundError(f"There is no key with the ID {key_id}.")
    return row


def _newest(session: Session, version_id: str) -> SignatureRow | None:
    return session.scalar(
        select(SignatureRow)
        .where(SignatureRow.version_id == version_id)
        .order_by(SignatureRow.id.desc())
        .limit(1)
    )


def _key(row: KeyRow, on_this_computer: bool) -> Key:
    return Key(
        id=row.id,
        public_key=row.public_key,
        label=row.label,
        state=KeyState(row.state),
        is_own=row.is_own,
        created_at=row.created_at,
        decided_at=row.decided_at,
        decided_by=row.decided_by,
        on_this_computer=on_this_computer,
    )
