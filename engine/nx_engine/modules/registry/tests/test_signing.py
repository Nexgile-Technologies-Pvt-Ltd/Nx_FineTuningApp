"""REG-8: a changed adapter is never loaded, on any path."""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from nx_engine.contracts.registry import (
    BaseModelMismatchError,
    FileChangedError,
    Health,
    InvalidVersionError,
    KeyNotTrustedError,
    KeyState,
    LoadPurpose,
    LoadRefusedError,
    SecretStoreLockedError,
    SignatureInvalidError,
    SignatureMissingError,
    SignedBy,
    Version,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import SecretStoreState
from nx_engine.fakes.projects import FRAUD_LINE_ID
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_base, sample_digest
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.imports import Importer, ImportRequest, UnsafeFileError, check_file
from nx_engine.modules.registry.signing import (
    CannotSignError,
    NoSecretStoreError,
    SignedStatement,
    SigningKeyMissingError,
)

from .contract_suite import DANA
from .support import World

every_purpose = pytest.mark.parametrize("purpose", LoadPurpose)


def load(world: World, version: Version, purpose: LoadPurpose = LoadPurpose.CHAT) -> SignedBy:
    permit = world.service.check_load(version.id, purpose, base_digest=version.base.digest)
    assert permit.files == version.files
    return permit.signed_by


def change(world: World, statement: str, **values: object) -> None:
    """Somebody edits the database."""
    with world.engine.connect().execution_options(nx_write=True) as connection, connection.begin():
        assert connection.execute(text(statement), values).rowcount == 1


@pytest.fixture
def other_world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "other.db")
    yield world
    world.database.close()


# Changed files, bases and records


@every_purpose
def test_a_version_of_this_workspace_is_signed_and_loads(
    world: World, purpose: LoadPurpose
) -> None:
    assert load(world, world.add(), purpose) is SignedBy.THIS_WORKSPACE


@every_purpose
@pytest.mark.parametrize("what", ["lost", "changed"])
def test_a_changed_file_is_never_loaded(world: World, purpose: LoadPurpose, what: str) -> None:
    version = world.add()
    load(world, version, purpose)
    getattr(world.files, what).add(version.files[0].digest)
    with pytest.raises(FileChangedError, match=r"adapter_model\.safetensors") as error:
        load(world, version, purpose)
    assert "Restore the file" in error.value.next_step
    assert world.service.get(version.id).health is Health.DAMAGED
    refused = world.security.audit.entries[-1]
    assert (refused.action, refused.details["purpose"]) == ("registry.load_refused", purpose)


@every_purpose
def test_a_changed_base_model_is_refused(world: World, purpose: LoadPurpose) -> None:
    version = world.add()
    with pytest.raises(BaseModelMismatchError, match="SAMPLE base model"):
        world.service.check_load(version.id, purpose, base_digest=sample_digest("other"))


@every_purpose
@pytest.mark.parametrize(
    ("statement", "part"),
    [
        ("UPDATE registry_files SET digest = :new WHERE position = 0", "files"),
        ("UPDATE registry_versions SET base_digest = :new", "base model"),
        ("UPDATE registry_versions SET base_licence = :new", "record"),
        ("UPDATE registry_version_datasets SET digest = :new", "record"),
    ],
)
def test_a_record_that_was_edited_is_refused(
    world: World, purpose: LoadPurpose, statement: str, part: str
) -> None:
    version = world.add()
    change(world, statement, new=sample_digest("edited"))
    edited = world.service.get(version.id)
    with pytest.raises(SignatureInvalidError, match=part):
        load(world, edited, purpose)


def test_an_edited_statement_or_a_borrowed_signature_is_refused(world: World) -> None:
    first, second = world.add("run-1"), world.add("run-2")
    change(
        world,
        "UPDATE registry_signatures SET (statement, signature) = "
        "(SELECT statement, signature FROM registry_signatures WHERE version_id = :first) "
        "WHERE version_id = :second",
        first=first.id,
        second=second.id,
    )
    with pytest.raises(SignatureInvalidError, match="changed after it was signed"):
        load(world, second)
    change(
        world,
        "UPDATE registry_signatures SET statement = replace(statement, '4bit', '8bit') "
        "WHERE version_id = :first",
        first=first.id,
    )
    with pytest.raises(SignatureInvalidError, match="not valid"):
        load(world, first)


def test_a_foreign_key_put_into_the_records_is_found(world: World) -> None:
    """Somebody replaces the key and signs everything again with their own."""
    version = world.add()
    private = crypto.new_private_key()
    public = crypto.public_key(private)
    old = world.service.signer.newest_signature(version.id)
    assert old is not None
    own = world.service.signer.list_keys()[0]
    with world.engine.connect().execution_options(nx_write=True) as connection, connection.begin():
        connection.execute(
            text(
                "INSERT INTO registry_keys (id, public_key, label, is_own, state, created_at) "
                "SELECT :id, :public, label, true, 'active', created_at FROM registry_keys"
            ),
            {"id": crypto.key_id(public), "public": public},
        )
        connection.execute(
            text("UPDATE registry_signatures SET key_id = :id, signature = :signature"),
            {
                "id": crypto.key_id(public),
                "signature": crypto.sign(private, crypto.VERSION_STATEMENT, old.statement),
            },
        )
        connection.execute(
            text("UPDATE registry_keys SET public_key = :public WHERE id = :own"),
            {"public": public, "own": own.id},
        )
        connection.execute(
            text("UPDATE registry_keys SET state = 'old' WHERE id = :id"),
            {"id": crypto.key_id(public)},
        )
    with pytest.raises(SignatureInvalidError, match="secret store"):
        load(world, version)


def test_a_signature_for_another_purpose_does_not_count() -> None:
    private = crypto.new_private_key()
    public = crypto.public_key(private)
    signature = crypto.sign(private, crypto.EVIDENCE_PACK, "{}")
    assert crypto.is_valid(public, crypto.EVIDENCE_PACK, "{}", signature)
    assert not crypto.is_valid(public, crypto.VERSION_STATEMENT, "{}", signature)
    assert not crypto.is_valid(public, crypto.EVIDENCE_PACK, "{}", "not hexadecimal")


# The key


def test_the_private_key_is_only_in_the_secret_store(world: World) -> None:
    world.add()
    key = world.service.signer.list_keys()[0]
    private = world.security.secrets.get(f"registry/signing/{key.id}").reveal()
    assert crypto.key_id(crypto.public_key(private)) == key.id
    assert key.on_this_computer
    with world.engine.connect() as connection:
        rows = [
            str(tuple(row))
            for name in inspect(connection).get_table_names()
            for row in connection.execute(text(f'SELECT * FROM "{name}"'))
        ]
    dump = "\n".join(rows)
    assert key.public_key in dump
    assert private not in dump
    assert private not in str(world.security.audit.entries)


def test_after_a_move_old_signatures_are_checked_and_new_ones_need_a_new_key(
    world: World,
) -> None:
    before = world.add("run-1")
    old_key = world.service.signer.list_keys()[0]
    world.security.secrets.lose(f"registry/signing/{old_key.id}")
    assert load(world, before) is SignedBy.THIS_WORKSPACE

    after = world.add("run-2")
    with pytest.raises(SignatureMissingError):
        load(world, after)
    with pytest.raises(SigningKeyMissingError, match="not on this computer"):
        world.service.signer.sign_own(after.id, reason="A reason.")
    assert not world.service.signer.list_keys()[0].on_this_computer

    new_key = world.service.signer.create_key(reason="A new computer.")
    world.service.signer.sign_own(after.id, reason="Made on the old computer.")
    assert load(world, before) is SignedBy.THIS_WORKSPACE
    assert load(world, after) is SignedBy.THIS_WORKSPACE
    states = {key.id: key.state for key in world.service.signer.list_keys()}
    assert states == {old_key.id: KeyState.OLD, new_key.id: KeyState.ACTIVE}


@every_purpose
def test_a_locked_secret_store_never_skips_the_check(world: World, purpose: LoadPurpose) -> None:
    version = world.add()
    world.security.secrets.state = SecretStoreState.LOCKED
    with pytest.raises(SecretStoreLockedError) as error:
        load(world, version, purpose)
    assert "Unlock" in error.value.next_step
    world.security.secrets.state = SecretStoreState.READY
    load(world, version, purpose)


def test_a_run_that_ends_while_the_store_is_locked_is_kept_and_signed_later(
    world: World,
) -> None:
    world.security.secrets.state = SecretStoreState.LOCKED
    version = world.add()
    check = world.service.can_serve(version.id)
    assert not check.allowed and "no signature" in check.reasons[0]
    with pytest.raises(SignatureMissingError):
        world.service.set_status(version.id, VersionStatus.LIVE, reason="A reason.")
    world.security.secrets.state = SecretStoreState.READY
    world.service.signer.sign_own(version.id, reason="The store was locked.")
    assert load(world, version) is SignedBy.THIS_WORKSPACE


def test_without_a_secret_store_the_user_chooses_a_key_for_this_session(world: World) -> None:
    world.security.secrets.state = SecretStoreState.UNAVAILABLE
    version = world.add()
    assert world.service.signer.list_keys() == ()
    with pytest.raises(NoSecretStoreError):
        world.service.signer.sign_own(version.id, reason="A reason.")
    world.service.signer.create_key(reason="No secret store here.", session_only=True)
    world.service.signer.sign_own(version.id, reason="A reason.")
    assert load(world, version) is SignedBy.THIS_WORKSPACE


def test_an_adapter_from_before_this_feature_is_signed_once_with_a_note(world: World) -> None:
    version = world.add()
    change(world, "DELETE FROM registry_signatures")
    with pytest.raises(SignatureMissingError, match="has no signature"):
        load(world, version)
    world.service.signer.sign_own(version.id, reason="Made before signatures.", actor=DANA)
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.actor) == ("registry.version_signed", DANA)
    assert entry.details["reason"] == "Made before signatures."
    assert load(world, version) is SignedBy.THIS_WORKSPACE


# From outside


def safetensors(content: bytes = b"\0" * 8) -> bytes:
    header = json.dumps(
        {"w": {"dtype": "F32", "shape": [len(content) // 4], "data_offsets": [0, len(content)]}}
    ).encode()
    return struct.pack("<Q", len(header)) + header + content


def adapter_files(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        "adapter_model.safetensors": safetensors(),
        "adapter_config.json": b'{"peft_type": "LORA", "auto_mapping": null}',
    }
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return {name: folder / name for name in files}


def request(folder: Path, signed: SignedStatement | None = None) -> ImportRequest:
    return ImportRequest(
        line_id=SAMPLE_LINE_ID,
        base=sample_base(),
        files=adapter_files(folder),
        owner_name="Sample Owner",
        note="From the Sample team.",
        signed=signed,
    )


def importer(world: World) -> Importer:
    return Importer(registry=world.service, files=world.files)


@every_purpose
def test_an_import_without_a_signature_is_marked_and_needs_a_decision(
    world: World, tmp_path: Path, purpose: LoadPurpose
) -> None:
    version = importer(world).run(request(tmp_path))
    assert version.origin is VersionOrigin.IMPORT
    with pytest.raises(SignatureMissingError, match="not signed by you"):
        load(world, version, purpose)
    with pytest.raises(CannotSignError, match="came from outside"):
        world.service.signer.sign_own(version.id, reason="It is mine.")
    with pytest.raises(CannotSignError, match="needs a reason"):
        world.service.signer.accept_import(version.id, reason=" ")
    world.service.signer.accept_import(version.id, reason="I know the author.")
    world.allow(version.id)
    assert load(world, version, purpose) is SignedBy.NOT_SIGNED_BY_YOU


def exported(world: World, folder: Path) -> SignedStatement:
    """A signature that another workspace made for these files."""
    version = importer(world).run(request(folder))
    world.service.signer.accept_import(version.id, reason="Only for the test.")
    signed = world.service.signer.newest_signature(version.id)
    assert signed is not None
    return signed


def test_a_signature_of_another_workspace_counts_after_the_user_confirms_its_key(
    world: World, other_world: World, tmp_path: Path
) -> None:
    signed = exported(other_world, tmp_path)
    version = importer(world).run(request(tmp_path, signed))
    with pytest.raises(KeyNotTrustedError, match="not confirmed") as error:
        load(world, version)
    key = next(k for k in world.service.signer.list_keys() if not k.is_own)
    assert key.state is KeyState.UNKNOWN
    assert key.fingerprint in error.value.detail
    assert key.id == other_world.service.signer.list_keys()[0].id

    world.service.signer.decide_key(key.id, trust=True, label="Sample team", reason="Compared.")
    assert load(world, version) is SignedBy.TRUSTED_KEY

    second = importer(world).run(request(tmp_path, signed))
    assert second.id == version.id

    world.service.signer.decide_key(key.id, trust=False, reason="It was stolen.")
    with pytest.raises(KeyNotTrustedError, match="not trusted any more"):
        load(world, version)


def test_an_import_is_kept_and_signed_later_when_the_signing_key_is_not_here(
    world: World, other_world: World, tmp_path: Path
) -> None:
    signed = exported(other_world, tmp_path / "a")
    first = importer(world).run(request(tmp_path / "a", signed))
    signer = world.service.signer
    key = next(k for k in signer.list_keys() if not k.is_own)
    signer.decide_key(key.id, trust=True, label="Sample team", reason="Compared.")

    world.security.secrets.state = SecretStoreState.LOCKED
    other = replace(request(tmp_path / "a", signed), line_id=FRAUD_LINE_ID)
    version = importer(world).run(other)
    assert version.id != first.id
    info = signer.info(version.id)
    assert info is not None
    assert (info.signed_by, info.is_trusted) == (None, True)
    with pytest.raises(SignatureMissingError, match="not signed here yet"):
        signer.check(version)

    world.security.secrets.state = SecretStoreState.READY
    signer.sign_own(version.id, reason="The store is open again.")
    assert signer.check(version).signed_by is SignedBy.TRUSTED_KEY


def test_a_signature_for_other_files_or_with_a_wrong_key_is_refused_before_storing(
    world: World, other_world: World, tmp_path: Path
) -> None:
    signed = exported(other_world, tmp_path / "a")
    wrong = request(tmp_path / "b", signed)
    wrong.files["adapter_model.safetensors"].write_bytes(safetensors(b"\1" * 8))
    with pytest.raises(SignatureInvalidError, match="files of this import"):
        importer(world).run(wrong)
    stranger = SignedStatement(
        statement=signed.statement,
        signature=signed.signature,
        public_key=crypto.public_key(crypto.new_private_key()),
    )
    with pytest.raises(SignatureInvalidError, match="not valid"):
        importer(world).run(request(tmp_path / "a", stranger))
    assert world.files.content == {}
    assert world.service.list_versions(SAMPLE_LINE_ID).items == ()


def test_an_import_says_where_it_came_from(world: World, tmp_path: Path) -> None:
    empty = ImportRequest(
        line_id=SAMPLE_LINE_ID,
        base=sample_base(),
        files=adapter_files(tmp_path),
        owner_name="Sample Owner",
        note="",
    )
    with pytest.raises(InvalidVersionError, match="note"):
        importer(world).run(empty)


def test_every_error_of_a_load_can_be_caught_as_one(world: World) -> None:
    assert issubclass(SecretStoreLockedError, LoadRefusedError)
    assert issubclass(KeyNotTrustedError, LoadRefusedError)
    assert issubclass(FileChangedError, LoadRefusedError)


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("adapter_model.safetensors", b"\x80\x04\x95pickle"),
        ("adapter_model.safetensors", b""),
        ("adapter_model.safetensors", safetensors()[:-1]),
        ("adapter_model.safetensors", safetensors() + b"more"),
        ("adapter_model.safetensors", struct.pack("<Q", 2**63) + b"{}"),
        ("adapter_model.safetensors", struct.pack("<Q", 2) + b"[]"),
        ("adapter_config.json", b"{"),
        ("adapter_config.json", b'{"auto_mapping": {"parent_library": "os"}}'),
        ("adapter_config.json", b'{"auto_mapping": {"parent_library": "transformers_evil"}}'),
        ("adapter_config.json", b'{"megatron_config": {"a": 1}}'),
        ("adapter_config.json", b'{"megatron_core": "evil"}'),
        ("config.json", b'{"auto_map": {"AutoModel": "modeling.Evil"}}'),
    ],
)
def test_a_file_that_could_run_code_or_is_broken_is_refused(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(UnsafeFileError):
        check_file(name, path)


@pytest.mark.parametrize(
    "config",
    [
        {"peft_type": "LORA", "megatron_core": "megatron.core", "megatron_config": None},
        {
            "auto_mapping": {
                "base_model_class": "Qwen2ForCausalLM",
                "parent_library": "transformers.models.qwen2.modeling_qwen2",
            }
        },
    ],
)
def test_a_normal_config_is_accepted(tmp_path: Path, config: dict[str, object]) -> None:
    path = tmp_path / "adapter_config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    check_file("adapter_config.json", path)
