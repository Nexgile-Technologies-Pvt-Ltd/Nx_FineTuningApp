"""The licence file of a team server, its clock, and the models that a bundle brings (E02.4)."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from nx_engine.__main__ import main
from nx_engine.core import bundle_files, db, host, licence, server
from nx_engine.core.api import create_app
from nx_engine.core.bundle_files import BundleFileError
from nx_engine.core.licence import State
from nx_engine.core.models import ServerRow
from nx_engine.core.modules import enabled_modules
from nx_engine.core.settings import Settings

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
KEY = Ed25519PrivateKey.from_private_bytes(b"made-up key for tests 209 209 20")
API = "/api/v1/core/server"


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    public = base64.b64encode(KEY.public_key().public_bytes_raw()).decode()
    monkeypatch.setattr(licence, "trusted_keys", lambda: {"nx-test": public})


def a_licence(
    ends_on: date, issued_on: date = date(2026, 12, 25), key: str = "nx-test"
) -> dict[str, Any]:
    content = {
        "schema": licence.SCHEMA,
        "id": "made-up",
        "customer": "Müller & Söhne (made up)",
        "issued_on": issued_on.isoformat(),
        "ends_on": ends_on.isoformat(),
    }
    signed = KEY.sign(licence.signed_bytes(content))
    return {"licence": content, "key": key, "ed25519": base64.b64encode(signed).decode()}


def judged(ends_in: int, now: datetime = NOW, seen: datetime | None = None) -> licence.Standing:
    text = json.dumps(a_licence(NOW.date() + timedelta(days=ends_in)))
    return licence.judge(text, now, seen)


@pytest.mark.parametrize(
    ("ends_in", "state", "days_left"),
    [
        (31, State.VALID, 31),
        (30, State.ENDS_SOON, 30),
        (0, State.ENDS_SOON, 0),
        (-1, State.ENDED, 0),
    ],
)
def test_the_last_day_counts_and_the_warning_comes_30_days_before(
    ends_in: int, state: State, days_left: int
) -> None:
    found = judged(ends_in)
    assert (found.state, found.days_left) == (state, days_left)
    assert bool(found.problems) == (state is not State.VALID)


def test_the_order_and_the_accents_of_the_file_do_not_matter() -> None:
    data = a_licence(NOW.date())
    data["licence"] = dict(reversed(data["licence"].items()))
    for ascii_only in (True, False):
        text = json.dumps(data, indent=7, ensure_ascii=ascii_only)
        assert licence.judge(text, NOW, None).licence is not None


def test_a_file_that_somebody_changed_does_not_count() -> None:
    changed = a_licence(NOW.date())
    changed["licence"]["ends_on"] = "2099-12-31"
    unknown = a_licence(NOW.date(), key="nx-somebody")
    for text, reason in (
        (json.dumps(changed), "changed after it was signed"),
        (json.dumps(unknown), "the key nx-somebody, which this version does not know"),
        ("no licence", "cannot be read"),
        ("[]", "cannot be read"),
    ):
        found = licence.judge(text, NOW, None)
        assert found.state is State.NOT_VALID
        assert found.problem
        assert reason in found.problem.detail


def test_a_clock_that_is_wrong_is_named() -> None:
    # It stands before the day on which the licence was written.
    early = judged(100, now=datetime(2019, 1, 1, tzinfo=UTC))
    assert early.state is State.NOT_VALID
    assert early.clock
    assert "says 2019-01-01 00:00 UTC, but the licence was written on 2026-12-25" in str(
        early.clock
    )
    # It was turned back to make a licence last longer.
    ended = NOW + timedelta(days=11)
    back = judged(10, now=NOW, seen=ended)
    assert back.state is State.ENDED
    assert back.clock
    assert "it was 2027-01-05 12:00 UTC here before" in str(back.clock)
    # A few hours of difference between two computers are nothing.
    assert judged(100, now=NOW, seen=NOW + timedelta(hours=20)).clock is None
    # It runs ahead: the message has the date, so that somebody can see it.
    ahead = judged(100, now=datetime(2099, 1, 1, tzinfo=UTC))
    assert ahead.problem
    assert "this server says that today is 2099-01-01" in ahead.problem.detail


# --- On a server ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def run(server_settings: Settings) -> Iterator[Any]:
    """Starts the server with a licence file."""
    assert server_settings.server
    there = server_settings.server
    open_now: list[TestClient] = []

    def start(text: str | None) -> TestClient:
        settings = replace(server_settings, server=replace(there, licence=text))
        server.migrate(settings, list(enabled_modules(frozenset(), settings.disable_modules)))
        headers = {"Authorization": f"Bearer {settings.token}"}
        client = TestClient(create_app(settings), "http://nx.example.com", headers=headers)
        client.__enter__()
        open_now.append(client)
        assert client.get("/health/ready").json() == {"status": "ready"}
        return client

    yield start
    for client in open_now:
        client.__exit__(None, None, None)


def test_a_server_whose_licence_has_ended_goes_on_without_new_training(
    run: Any, caplog: pytest.LogCaptureFixture
) -> None:
    long_ago = date(2020, 1, 31)
    client = run(json.dumps(a_licence(long_ago, date(2019, 1, 1))))
    said = client.get(f"{API}/licence").json()
    assert (said["state"], said["ends_on"], said["days_left"]) == ("ended", "2020-01-31", 0)
    assert [it["code"] for it in said["problems"]] == ["core.licence_ended"]
    with pytest.raises(
        licence.LicenceEndedError, match=r"New training is off\. Models that are there go on"
    ):
        licence.need()
    # Everything else works.
    assert client.post("/api/v1/hello/greetings", json={"name": "Zoë"}).status_code == 201
    watch = host.current()._backups
    assert watch
    watch.look()
    assert "ALERT core.licence_ended" in caplog.text


def test_a_server_without_a_licence_refuses_nothing(run: Any) -> None:
    client = run(None)
    assert client.get(f"{API}/licence").json()["state"] == "none"
    licence.need()


def test_the_server_remembers_how_late_it_was(run: Any) -> None:
    run(None)
    watch = host.current()._backups
    assert watch
    watch.stop()
    later = datetime.now(UTC) + timedelta(days=5)
    watch.look(later)
    with db.read_session() as session:
        assert session.scalars(sa.select(ServerRow.latest_time)).one() == later
    assert [it.code for it in licence.standing().problems] == ["core.clock_wrong"]
    watch.look()  # An earlier time never replaces it.
    with db.read_session() as session:
        assert session.scalars(sa.select(ServerRow.latest_time)).one() == later


def test_the_desktop_app_has_no_licence_file() -> None:
    assert json.loads(licence.KEYS.read_text(encoding="utf-8"))["keys"] is not None


# --- Models from a bundle ---------------------------------------------------------------------------------------------------


def an_image(folder: Path, **files: bytes) -> Path:
    """What the image of a bundle has inside. All of it is made up."""
    listed = []
    for name, content in files.items():
        path = f"models/small-base/{name}"
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        listed.append({"path": path, "size": len(content), "sha256": digest})
    contents = {
        "models": [{"id": "small-base", "role": "base model", "folder": "models/small-base"}],
        "packs": [{"kind": "gpu_server", "path": "packs/made-up.nxpack"}],
        "files": listed,
    }
    (folder / "contents.json").write_text(json.dumps(contents), encoding="utf-8")
    return folder


def test_the_files_of_a_bundle_are_copied_once(tmp_path: Path) -> None:
    source, data = an_image(tmp_path / "image", weights=b"one", config=b"{}"), tmp_path / "data"
    assert bundle_files.there(data) == bundle_files.Contents()
    assert bundle_files.bring(source, data) == 2
    assert bundle_files.bring(source, data) == 0
    [model] = bundle_files.there(data).models
    assert (model.folder / "weights").read_bytes() == b"one"
    # The next version has other weights, and one file less.
    newer = an_image(tmp_path / "newer", weights=b"two")
    assert bundle_files.bring(newer, data) == 1
    assert sorted(file.name for file in model.folder.iterdir()) == ["weights"]
    bundle_files.forget(data)
    assert not (data / "bundle").exists()


def test_a_copy_that_stopped_or_is_damaged_is_never_used(tmp_path: Path) -> None:
    source, data = an_image(tmp_path / "image", config=b"{}", weights=b"one"), tmp_path / "data"
    (source / "models/small-base/weights").write_bytes(b"xxx")
    with pytest.raises(BundleFileError, match="small-base/weights is not the file of the bundle"):
        bundle_files.bring(source, data)
    assert bundle_files.there(data) == bundle_files.Contents()
    (source / "models/small-base/weights").write_bytes(b"one")
    assert bundle_files.bring(source, data) == 1  # What was right before is not copied again.


def test_a_volume_that_is_too_small_is_named(tmp_path: Path) -> None:
    source = an_image(tmp_path / "image", weights=b"one")
    contents = json.loads((source / "contents.json").read_text())
    contents["files"][0]["size"] = 10**18
    (source / "contents.json").write_text(json.dumps(contents))
    with pytest.raises(BundleFileError) as error:
        bundle_files.bring(source, tmp_path / "data")
    assert "The models need 1000000000.0 GB" in error.value.detail
    assert "`data.size`" in error.value.next_step


def test_the_pod_copies_and_the_api_lists_them(
    server_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert server_settings.server
    settings = replace(server_settings, server=replace(server_settings.server, has_bundle=True))
    monkeypatch.setattr("nx_engine.core.server_settings.read", lambda _environment: settings)
    source = an_image(tmp_path / "image", weights=b"one")
    assert main(["--mode", "server", f"--bring-bundle={source}"]) == 0
    modules = list(enabled_modules(frozenset(), settings.disable_modules))
    server.migrate(settings, modules)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), "http://nx.example.com", headers=headers) as client:
        said = client.get(f"{API}/bundle").json()
        assert said["models"][0]["folder"] == str(settings.data_dir / "bundle/models/small-base")
        assert said["packs"][0]["file"].endswith("packs/made-up.nxpack")
    # Without the image, the next start removes the copy.
    without = replace(settings, server=replace(settings.server, has_bundle=False))  # type: ignore[type-var]
    with TestClient(create_app(without), "http://nx.example.com", headers=headers) as client:
        assert client.get(f"{API}/bundle").json() == {"models": [], "packs": []}
    assert not (settings.data_dir / "bundle").exists()
