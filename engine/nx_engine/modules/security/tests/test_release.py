"""The record of a release, our signatures and the plan for the keys (NFR-10)."""

from __future__ import annotations

import base64
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.security import MalwareFoundError, ScanFailedError
from nx_engine.modules.security.supply import __main__ as command
from nx_engine.modules.security.supply import bill, release, signing
from nx_engine.modules.security.supply.check import Finding, Result, Stops
from nx_engine.modules.security.supply.parts import ROOT, models
from nx_engine.modules.security.supply.release import Build, ReleaseError
from nx_engine.modules.security.supply.signing import PublicKey, Role, SigningError

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
PASSWORD = "only for this test, 16+"
RUN = "https://github.com/example/app/actions/runs/7/attempts/1"
BUILD = Build(commit="c0ffee", run=RUN)


class Key:
    """A key of a test, as `new-key` makes it."""

    def __init__(self) -> None:
        self.pem, self.id, self.public = signing.new_key(PASSWORD)
        self.private = signing.open_key(self.pem, PASSWORD)

    def listed(self, role: Role) -> PublicKey:
        return PublicKey(self.id, self.public, role, "2026-12-25")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "release"
    (folder / "win-x64").mkdir(parents=True)
    (folder / "app.AppImage").write_bytes(b"made-up installer for Linux")
    (folder / "win-x64/app.exe").write_bytes(b"made-up installer for Windows")
    return folder


def make(folder: Path, key: Key | None, keys: list[PublicKey], build: Build = BUILD) -> Path:
    private = key.private if key else None
    return release.make(folder, "1.0.0", build, NOW, checked={}, private=private, keys=keys)


# From a file back to the source


def test_each_file_leads_to_its_commit_and_its_build_run(folder: Path) -> None:
    key, spare = Key(), Key()
    keys = [key.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    make(folder, key, keys)
    found = release.verify(folder, signing.trusted(keys))
    assert (found.record["commit"], found.record["build_run"]) == ("c0ffee", RUN)
    assert found.files == [release.BILL, "app.AppImage", "win-x64/app.exe"]
    assert found.key == key.id
    # Somebody who loaded only one of the installers can check it too.
    (folder / "win-x64/app.exe").unlink()
    assert "app.AppImage" in release.verify(folder, signing.trusted(keys)).files


def test_a_changed_or_added_file_is_found(folder: Path) -> None:
    key, spare = Key(), Key()
    keys = [key.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    make(folder, key, keys)
    whole = (folder / "app.AppImage").read_bytes()
    (folder / "app.AppImage").write_bytes(whole.replace(b"Linux", b"linux"))
    with pytest.raises(ReleaseError, match="is not the file that was built"):
        release.verify(folder, signing.trusted(keys))
    (folder / "app.AppImage").write_bytes(whole)
    (folder / "other.exe").write_bytes(b"x")
    with pytest.raises(ReleaseError, match="does not belong to this release"):
        release.verify(folder, signing.trusted(keys))


def test_a_changed_record_is_found(folder: Path) -> None:
    key, spare = Key(), Key()
    keys = [key.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    record = make(folder, key, keys)
    record.write_text(record.read_text("utf-8").replace("c0ffee", "decafe"), encoding="utf-8")
    with pytest.raises(ReleaseError, match="changed after signing"):
        release.verify(folder, signing.trusted(keys))


def test_only_github_makes_a_release(folder: Path) -> None:
    key, spare = Key(), Key()
    keys = [key.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    with pytest.raises(ReleaseError, match="built by GitHub"):
        make(folder, key, keys, Build("c0ffee", None))


def test_a_test_build_says_what_it_is(folder: Path) -> None:
    record = make(folder, None, [], Build("c0ffee", None))
    assert json.loads(record.read_text("utf-8"))["test_build"] is True
    with pytest.raises(ReleaseError, match="not signed"):
        release.verify(folder, {})
    assert release.verify(folder, {}, allow_test=True).key is None


def test_a_release_without_its_signature_is_not_a_test_build(folder: Path) -> None:
    key, spare = Key(), Key()
    make(folder, key, [key.listed(Role.CURRENT), spare.listed(Role.SPARE)])
    (folder / release.SIGNATURE).unlink()
    with pytest.raises(ReleaseError, match="not signed"):
        release.verify(folder, {}, allow_test=True)


def test_an_empty_folder_is_no_release(tmp_path: Path) -> None:
    with pytest.raises(ReleaseError, match="no release file"):
        make(tmp_path, None, [], Build("c0ffee", None))


def test_the_build_names_its_run_and_refuses_changed_files(tmp_path: Path) -> None:
    def git(*arguments: str) -> None:
        who = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", *who, *arguments], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    (tmp_path / "file").write_text("one")
    git("add", "file")
    git("commit", "--no-gpg-sign", "-m", "first")
    github = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "example/app",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    build = release.this_build(github, tmp_path)
    assert (len(build.commit), build.run) == (40, RUN)
    assert release.this_build({}, tmp_path).run is None
    (tmp_path / "file").write_text("two")
    with pytest.raises(ReleaseError, match="differ from the commit"):
        release.this_build(github, tmp_path)


# The plan for the keys, tried with keys of a test (docs/decisions/E20.5.md)


def test_a_stolen_key(folder: Path) -> None:
    """Version 1 is out. Its key is stolen. The spare key takes over."""
    first, spare = Key(), Key()
    version_1 = [first.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    make(folder, first, version_1)
    release.verify(folder, signing.trusted(version_1))

    next_spare = Key()
    version_2 = [
        first.listed(Role.WITHDRAWN),
        spare.listed(Role.CURRENT),
        next_spare.listed(Role.SPARE),
    ]
    # The build refuses to sign with the stolen key, even by mistake.
    with pytest.raises(SigningError, match="No app trusts the key"):
        make(folder, first, version_2)
    make(folder, spare, version_2)
    # An app of version 1 takes the update, because it knows the spare key already.
    assert release.verify(folder, signing.trusted(version_1)).key == spare.id

    # Now the thief signs something. Version 2 refuses it. Version 1 would still take it, and
    # that is why everybody has to update.
    make(folder, first, version_1)
    with pytest.raises(ReleaseError, match="which is not trusted"):
        release.verify(folder, signing.trusted(version_2))
    assert release.verify(folder, signing.trusted(version_1)).key == first.id


def test_a_lost_key(folder: Path) -> None:
    """Nobody else has it, so what it has signed stays good until the next release."""
    lost, spare, next_spare = Key(), Key(), Key()
    before = [lost.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    after = [
        lost.listed(Role.WITHDRAWN),
        spare.listed(Role.CURRENT),
        next_spare.listed(Role.SPARE),
    ]
    make(folder, spare, after)
    assert release.verify(folder, signing.trusted(before)).key == spare.id


def test_a_key_file_is_useless_without_its_password() -> None:
    key = Key()
    assert key.pem.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    with pytest.raises(SigningError, match="cannot be opened"):
        signing.open_key(key.pem, PASSWORD + "x")
    with pytest.raises(SigningError, match="16 characters"):
        signing.new_key("too short")


@pytest.mark.parametrize(
    ("roles", "problem"),
    [
        ((Role.CURRENT,), "exactly one spare"),
        ((Role.CURRENT, Role.CURRENT, Role.SPARE), "exactly one current"),
        ((Role.WITHDRAWN,), "exactly one current"),
    ],
)
def test_there_is_always_one_key_and_one_spare(
    tmp_path: Path, roles: tuple[Role, ...], problem: str
) -> None:
    with pytest.raises(SigningError, match=problem):
        signing.read_keys(write_keys(tmp_path, *(Key().listed(role) for role in roles)))


def test_a_mixed_up_list_of_keys_is_refused(tmp_path: Path) -> None:
    one, two = Key(), Key()
    wrong = PublicKey(one.id, two.public, Role.CURRENT, "2026-12-25")
    with pytest.raises(SigningError, match="does not belong"):
        signing.read_keys(write_keys(tmp_path, wrong, two.listed(Role.SPARE)))
    twice = (one.listed(Role.CURRENT), one.listed(Role.SPARE))
    with pytest.raises(SigningError, match="twice"):
        signing.read_keys(write_keys(tmp_path, *twice))
    (tmp_path / "keys.json").write_text("[]")
    with pytest.raises(SigningError, match="cannot be read"):
        signing.read_keys(tmp_path / "keys.json")


def test_the_real_list_of_keys_can_be_read() -> None:
    signing.read_keys()


def write_keys(folder: Path, *keys: PublicKey) -> Path:
    entries = [
        {"id": it.id, "ed25519": it.ed25519, "role": it.role, "since": it.since} for it in keys
    ]
    file = folder / "keys.json"
    file.write_text(json.dumps({"keys": entries}))
    return file


@pytest.mark.parametrize("text", ["", "{}", '{"key": 1}', '{"key": "a", "ed25519": "%"}'])
def test_a_damaged_signature_is_refused(text: str) -> None:
    with pytest.raises(SigningError, match="cannot be read"):
        signing.verify(b"content", text.encode(), {})


def test_the_format_is_the_one_of_the_packs() -> None:
    key, spare = Key(), Key()
    signature = signing.sign(
        b"list", key.private, [key.listed(Role.CURRENT), spare.listed(Role.SPARE)]
    )
    data = json.loads(signature)
    assert set(data) == {"key", "ed25519"}
    key.private.public_key().verify(base64.b64decode(data["ed25519"]), b"list")


# The commands


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch, folder: Path, tmp_path: Path) -> tuple[Key, list[str]]:
    """A release build in which every check passes. A test then lets one of them fail."""
    key, spare = Key(), Key()
    keys = write_keys(tmp_path, key.listed(Role.CURRENT), spare.listed(Role.SPARE))
    monkeypatch.setattr(signing, "read_keys", lambda _read=signing.read_keys: _read(keys))
    monkeypatch.setattr(release, "this_build", lambda: BUILD)
    monkeypatch.setattr(command, "_look", lambda _base: Result((), counted=3))
    monkeypatch.setattr(command, "_scan", lambda _paths: 0)
    monkeypatch.setenv("NX_RELEASE_KEY", key.pem.decode())
    monkeypatch.setenv("NX_RELEASE_KEY_PASSWORD", PASSWORD)
    return key, ["record", str(folder), "--version", "1.0.0"]


def test_the_commands_make_and_check_a_release(
    ready: tuple[Key, list[str]], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key, arguments = ready
    assert command.main(arguments) == 0
    assert command.main(["verify", str(folder)]) == 0
    shown = capsys.readouterr().out
    assert f"signed with {key.id}" in shown
    assert RUN in shown


HOLE = Finding(Stops.RELEASE, "made-up 1.0", "CVE-1, critical")


@pytest.mark.parametrize(
    ("result", "code"),
    [(Result((HOLE,)), command.FAILED), (Result((), ("no network",)), command.NOT_CHECKED)],
    ids=["a critical hole", "not checked"],
)
def test_a_release_with_a_critical_hole_is_not_made(
    ready: tuple[Key, list[str]],
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: Result,
    code: int,
) -> None:
    monkeypatch.setattr(command, "_look", lambda _base: result)
    assert command.main(ready[1]) == code
    assert not (folder / release.RECORD).exists()
    # A test build is made, and its record says what is wrong.
    assert command.main([*ready[1], "--test-build"]) == 0
    record: dict[str, Any] = json.loads((folder / release.RECORD).read_text("utf-8"))
    assert record["checked"]["passed"] is False


@pytest.mark.parametrize(
    "error",
    [ScanFailedError("There is none."), MalwareFoundError("app.exe", "Bad.One", "ClamAV")],
)
def test_a_release_that_was_not_scanned_is_not_made(
    ready: tuple[Key, list[str]], folder: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(_paths: list[Path]) -> int:
        raise error

    monkeypatch.setattr(command, "_scan", fail)
    assert command.main(ready[1]) == command.FAILED
    assert not (folder / release.RECORD).exists()


def test_without_the_key_there_is_no_release(
    ready: tuple[Key, list[str]], folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NX_RELEASE_KEY")
    assert command.main(ready[1]) == command.FAILED
    assert not (folder / release.RECORD).exists()


def test_a_new_key_never_lands_in_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NX_RELEASE_KEY_PASSWORD", PASSWORD)
    assert command.main(["new-key", "--out", str(ROOT / "key.pem")]) == command.FAILED
    assert not (ROOT / "key.pem").exists()
    assert command.main(["new-key", "--out", str(tmp_path / "key.pem")]) == 0
    shown = capsys.readouterr().out
    private = signing.open_key((tmp_path / "key.pem").read_bytes(), PASSWORD)
    assert signing.key_id(private.public_key()) in shown
    assert "PRIVATE" not in shown


# The bill of the models and packs


def test_the_bill_names_every_model_and_every_part_of_every_pack() -> None:
    listing = bill.models_and_packs("1.0.0", "c0ffee", NOW)
    names = {item["bom-ref"] for item in [*listing["components"], *listing["services"]]}
    assert {f"model:{item['id']}" for item in models()} <= names
    packs = [item for item in listing["components"] if item["bom-ref"].startswith("pack:")]
    assert len(packs) >= 5
    for part in (part for pack in packs for part in pack["components"]):
        assert part["hashes"] and part["licenses"] and part["externalReferences"]
    weights = [it for it in listing["components"] if it["type"] == "machine-learning-model"]
    assert all(item["licenses"] and item["version"] != "not stated" for item in weights)


def test_the_same_release_gives_the_same_bill() -> None:
    one, two = (bill.models_and_packs("1.0.0", "c0ffee", NOW) for _ in range(2))
    assert one == two
