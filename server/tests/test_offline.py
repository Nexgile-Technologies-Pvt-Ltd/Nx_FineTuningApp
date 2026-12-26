"""The bundle for a network without internet (E02.4): the list, the signature, the parts and the registry."""

from __future__ import annotations

import base64
import ipaddress
import json
import random
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.modules.security.supply import release, signing

from server.offline import make as maker
from server.offline.nx_bundle import bundle, parts, registry, signature

from . import wall
from .a_registry import SIGN_IN, ARegistry

PASSWORD = "a made-up password for the key"
NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
BUILD = release.Build("0" * 40, "https://example.com/made-up-run")


# --- The signature -------------------------------------------------------------------------------------------------

RFC_8032 = [  # Section 7.1: the public key, the message and the signature
    (
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


@pytest.mark.parametrize(("public", "message", "signed"), RFC_8032)
def test_the_examples_of_the_rfc(public: str, message: str, signed: str) -> None:
    key, content, value = map(bytes.fromhex, (public, message, signed))
    assert signature.is_right(key, content, value)
    assert not signature.is_right(key, content + b"x", value)


def test_it_agrees_with_the_library() -> None:
    chance = random.Random(209)
    for _ in range(20):
        private = Ed25519PrivateKey.from_private_bytes(chance.randbytes(32))
        content = chance.randbytes(chance.randrange(2000))
        value, key = private.sign(content), private.public_key().public_bytes_raw()
        assert signature.is_right(key, content, value)
        broken = bytearray(value)
        broken[chance.randrange(64)] ^= 1 << chance.randrange(8)
        assert not signature.is_right(key, content, bytes(broken))
        assert not signature.is_right(key[::-1], content, value)
        # The same signature with a larger number, which a careless check would accept.
        larger = int.from_bytes(value[32:], "little") + signature._ORDER
        assert not signature.is_right(key, content, value[:32] + larger.to_bytes(32, "little"))


# --- A small bundle, made with stand-ins for docker and helm ------------------------------------------------------------


@pytest.fixture
def keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Made-up keys for releases."""
    made = {role: signing.new_key(PASSWORD) for role in ("current", "spare")}
    entries = [
        {"id": key_id, "ed25519": public, "role": role, "since": "2026-12-25"}
        for role, (_, key_id, public) in made.items()
    ]
    file = tmp_path / "keys.json"
    file.write_text(json.dumps({"keys": entries}), encoding="utf-8")
    monkeypatch.setenv("NX_RELEASE_KEY_PASSWORD", PASSWORD)
    known = signing.read_keys(file)
    monkeypatch.setattr(signing, "read_keys", lambda: known)
    (tmp_path / "key.pem").write_bytes(made["current"][0])
    return signing.trusted(known)


def an_image(target: Path) -> None:
    """What `docker save` writes for a small image: for Linux, with a note about the build beside it."""
    layout = maker.Layout(target)
    file = target / "program"
    file.write_bytes(b"made-up program")
    layer = layout.add_file(file, "app/program", "")
    file.unlink()
    config = {
        "architecture": "amd64",
        "os": "linux",
        "rootfs": {"type": "layers", "diff_ids": [layer["digest"]]},
    }

    def listed(content: Any) -> dict[str, Any]:
        settings = layout.add(json.dumps(content).encode(), "")
        kind = "application/vnd.oci.image.config.v1+json"
        data = {
            "schemaVersion": 2,
            "mediaType": maker.MANIFEST,
            "config": {"mediaType": kind, **settings},
            "layers": [layer],
        }
        return {"mediaType": maker.MANIFEST, **layout.add(json.dumps(data).encode(), "")}

    index = {
        "schemaVersion": 2,
        "mediaType": registry.INDEX,
        "manifests": [
            {**listed(config), "platform": {"os": "linux", "architecture": "amd64"}},
            {**listed({"note": 1}), "platform": {"os": "unknown", "architecture": "unknown"}},
            {
                "mediaType": maker.MANIFEST,
                "digest": "sha256:" + "0" * 64,
                "size": 1,
                "platform": {"os": "linux", "architecture": "arm64"},
            },
        ],
    }
    entry = {"mediaType": registry.INDEX, **layout.add(json.dumps(index).encode(), "")}
    (target / "index.json").write_text(json.dumps({"manifests": [entry]}), encoding="utf-8")


@pytest.fixture
def folder(tmp_path: Path, keys: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Path:
    """A signed bundle with a server, a base model and a teacher. All of it is made up."""
    an_image(tmp_path / "saved")

    def pretend(command: list[str], **_: Any) -> None:
        if command[0] == "docker":
            import tarfile

            with tarfile.open(command[-1], "w") as archive:
                archive.add(tmp_path / "saved", ".")
        else:
            chart = Path(command[-1])
            chart.mkdir()
            (chart / "nx-server-1.2.3.tgz").write_bytes(b"made-up chart")

    monkeypatch.setattr(subprocess, "run", pretend)
    for name in ("small-base", "small-teacher"):
        model = tmp_path / name
        model.mkdir()
        (model / "model.safetensors").write_bytes(random.Random(name).randbytes(3_000_000))
        (model / "config.json").write_text("{}")
        (model / "LICENSE").write_text(f"Made-up licence of {name}")
    (tmp_path / "bundle.toml").write_text(
        """
        version = "1.2.3"
        server = "nx-server:dev"
        [[models]]
        id = "small-base"
        role = "base model"
        folder = "small-base"
        [[models]]
        id = "small-teacher"
        role = "teacher"
        folder = "small-teacher"
        """
    )
    return make(tmp_path)


def make(tmp_path: Path, name: str = "bundle", *, signed: bool = True) -> Path:
    key = (tmp_path / "key.pem").read_bytes() if signed else None
    return maker.make(tmp_path / "bundle.toml", tmp_path / name, now=NOW, build=BUILD, key=key)


def opened(folder: Path, keys: dict[str, str], **more: Any) -> bundle.Bundle:
    found = bundle.open_bundle(folder, keys, **more)
    bundle.verify(found)
    return found


def weights_of(folder: Path, model: str) -> Path:
    """The file of the bundle with the weights of a model."""
    data = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    [path] = [
        it["path"] for it in data["files"] if it.get("about") == f"{model}: model.safetensors"
    ]
    return folder / str(path)


def test_a_bundle_is_complete_and_signed(folder: Path, keys: dict[str, str]) -> None:
    found = opened(folder, keys)
    assert (found.version, found.key) == ("1.2.3", next(iter(keys)))
    names = {entry.path for entry in found.files}
    assert {"chart/nx-server-1.2.3.tgz", "licences/small-teacher-LICENSE"} <= names
    server, models = registry.images(folder)
    assert (server.repository, models.repository) == ("nx-server", "nx-models")
    # The image with the models has everything of the server, and each file in a layer of its own.
    lists = [json.loads(registry.blob(folder, it.digest).read_text()) for it in (server, models)]
    assert lists[1]["layers"][: len(lists[0]["layers"])] == lists[0]["layers"]
    assert len(lists[1]["layers"]) == 1 + 6 + 1
    config = json.loads(registry.blob(folder, lists[1]["config"]["digest"]).read_text())
    assert config["rootfs"]["diff_ids"] == [it["digest"] for it in lists[1]["layers"]]
    assert found.data["models"][1] == {
        "id": "small-teacher",
        "role": "teacher",
        "folder": "models/small-teacher",
    }


def test_every_file_that_is_wrong_is_named(folder: Path, keys: dict[str, str]) -> None:
    weights = weights_of(folder, "small-base")
    content = bytearray(weights.read_bytes())
    content[1_000_000] ^= 1
    weights.write_bytes(content)
    (folder / "chart/nx-server-1.2.3.tgz").unlink()
    (folder / "chart/more.tgz").write_bytes(b"")
    with pytest.raises(bundle.BundleError) as error:
        opened(folder, keys)
    said = str(error.value)
    assert (
        f"“{weights.relative_to(folder).as_posix()}” (small-base: model.safetensors) is not the file"
        in said
    )
    assert "“chart/nx-server-1.2.3.tgz” is missing" in said
    assert "“chart/more.tgz” does not belong" in said
    assert len(said.splitlines()) == 4


def test_a_list_that_somebody_changed_is_refused(folder: Path, keys: dict[str, str]) -> None:
    listed = folder / "bundle.json"
    right = listed.read_text(encoding="utf-8")
    listed.write_text(right.replace("1.2.3", "1.2.4"), encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="the list was changed after it was signed"):
        bundle.open_bundle(folder, keys)
    listed.write_text(right, encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="which this tool does not trust"):
        bundle.open_bundle(folder, {})
    (folder / "bundle.json.sig").unlink()
    with pytest.raises(bundle.BundleError, match="Its list is not signed"):
        bundle.open_bundle(folder, keys, allow_test=True)


def test_a_test_build_has_to_be_wanted(folder: Path, tmp_path: Path, keys: dict[str, str]) -> None:
    test = make(tmp_path, "test", signed=False)
    with pytest.raises(bundle.BundleError, match="--allow-test-build"):
        bundle.open_bundle(test, keys)
    assert opened(test, keys, allow_test=True).key is None


@pytest.mark.parametrize("path", ["../out", "/etc/passwd", "a/../../b", "c:\\x", "a\\b", ""])
def test_a_path_never_leaves_the_folder(path: str) -> None:
    assert not bundle.safe(path)


def test_code_and_models_without_a_licence_are_not_packed(
    folder: Path, tmp_path: Path, keys: dict[str, str]
) -> None:
    code = tmp_path / "small-base/modeling.py"
    code.write_text("print('made up')")
    with pytest.raises(maker.MakeError, match=r"modeling\.py is not allowed"):
        make(tmp_path, "with-code")
    code.unlink()
    (tmp_path / "small-base/LICENSE").unlink()
    with pytest.raises(maker.MakeError, match="The licence of small-base is missing"):
        make(tmp_path, "without-licence")


# --- Parts -------------------------------------------------------------------------------------------------------------


@pytest.fixture
def in_parts(folder: Path, tmp_path: Path, keys: dict[str, str]) -> list[Path]:
    return parts.split(opened(folder, keys), tmp_path / "parts", 1_500_000)


def test_parts_from_several_disks_give_the_same_bundle(
    in_parts: list[Path], tmp_path: Path, keys: dict[str, str], folder: Path
) -> None:
    assert len(in_parts) == 5
    assert {part.stat().st_size for part in in_parts[:-1]} == {1_500_000}
    other = tmp_path / "another disk"
    other.mkdir()
    shutil.move(in_parts[2], other)
    parts.join([tmp_path / "parts", other], tmp_path / "again")
    assert opened(tmp_path / "again", keys).files == opened(folder, keys).files


def test_every_part_that_is_wrong_is_named(in_parts: list[Path], tmp_path: Path) -> None:
    in_parts[1].unlink()
    with in_parts[3].open("r+b") as part:
        part.seek(700_000)
        part.write(b"x")
    in_parts[4].write_bytes(in_parts[4].read_bytes()[:-1])
    with pytest.raises(bundle.BundleError) as error:
        parts.join([tmp_path / "parts"], tmp_path / "again")
    assert str(error.value).splitlines() == [
        "3 of 5 parts cannot be used. Copy them again:",
        "“nx-bundle-1.2.3.002” is missing.",
        "“nx-bundle-1.2.3.004” is damaged.",
        "“nx-bundle-1.2.3.005” is damaged.",
    ]
    assert not (tmp_path / "again").exists()


# --- The registry -------------------------------------------------------------------------------------------------------


@pytest.fixture
def a_registry() -> Iterator[Callable[..., ARegistry]]:
    started: list[ARegistry] = []

    def start(**settings: Any) -> ARegistry:
        started.append(ARegistry(**settings))
        return started[-1]

    yield start
    for it in started:
        it.shutdown()


def the_tool(tmp_path: Path, *arguments: object, python: str = sys.executable) -> Any:
    """Run the tool as a customer does: one file, with no package of ours beside it."""
    tool = maker.make_tool(tmp_path / "nx-bundle.pyz", tmp_path / "keys.json")
    command = [python, "-I", str(tool), *map(str, arguments)]
    return subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")


@pytest.mark.parametrize("tokens", [True, False])
def test_the_tool_checks_and_loads_a_bundle(
    tokens: bool,
    folder: Path,
    tmp_path: Path,
    a_registry: Callable[..., ARegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()  # The tool is a program of its own.
    there = a_registry(tokens=tokens)
    (tmp_path / "password").write_text(SIGN_IN.partition(":")[2] + "\n")
    where = ("--registry", f"{there.address}/ai/team", "--plain-http")
    signed_in = ("--user", "nx", "--password-file", tmp_path / "password")
    done = the_tool(tmp_path, "load", folder, *where, *signed_in)
    assert done.returncode == 0, done.stderr
    server, models = registry.images(folder)
    assert set(there.manifests) == {("ai/team/nx-server", "1.2.3"), ("ai/team/nx-models", "1.2.3")}
    assert (
        there.manifests["ai/team/nx-server", "1.2.3"]
        == registry.blob(folder, server.digest).read_bytes()
    )
    values = (tmp_path / "offline-values.yaml").read_text()
    assert f"repository: {there.address}/ai/team/nx-server" in values
    assert f"image: {there.address}/ai/team/nx-models:1.2.3@{models.digest}" in values
    # What is there is not sent again.
    sent = len(there.sent)
    assert the_tool(tmp_path, "load", folder, *where, *signed_in).returncode == 0
    assert len(there.sent) == sent == len(set(there.sent))

    done = the_tool(tmp_path, "load", folder, *where)
    assert (done.returncode, "refuses the sign-in" in done.stderr) == (1, True)


def test_nothing_of_a_changed_bundle_reaches_the_registry(
    folder: Path,
    tmp_path: Path,
    a_registry: Callable[..., ARegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()
    there = a_registry(tokens=False)
    (tmp_path / "password").write_text("made-up")
    weights_of(folder, "small-teacher").write_bytes(b"something else")
    where = ("--registry", there.address, "--plain-http")
    done = the_tool(
        tmp_path, "load", folder, *where, "--user", "nx", "--password-file", tmp_path / "password"
    )
    assert done.returncode == 1
    assert "small-teacher: model.safetensors" in done.stderr
    assert not there.sent and not there.manifests


def test_a_proxy_that_refuses_large_files_is_explained(
    folder: Path, a_registry: Callable[..., ARegistry]
) -> None:
    there = a_registry(tokens=False, limit=1_000_000)
    with pytest.raises(registry.RegistryError, match=r"HTTP 413.*limit for the size of a request"):
        for image in registry.images(folder):
            registry.Registry(there.address, user="nx", password="made-up", plain_http=True).push(
                folder, image
            )


def test_a_registry_without_encryption_needs_the_word_of_the_admin(
    a_registry: Callable[..., ARegistry],
) -> None:
    there = a_registry()
    with pytest.raises(registry.RegistryError, match="No answer from"):
        registry.Registry(there.address).check()
    with pytest.raises(registry.RegistryError, match="without https://"):
        registry.Registry(f"https://{there.address}")


def test_the_tool_splits_joins_and_verifies(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    assert the_tool(tmp_path, "split", folder, "--size", "2MB", "--to", "parts").returncode == 0
    joined = the_tool(tmp_path, "join", "parts", "--to", "again")
    assert joined.returncode == 0, joined.stderr
    checked = the_tool(tmp_path, "verify", "again")
    assert "Every file is the one that was packed." in checked.stdout
    too_small = the_tool(tmp_path, "split", folder, "--size", "10KB", "--to", "small")
    assert too_small.returncode == 2


@pytest.mark.skipif(not shutil.which("python3.9"), reason="not run: no Python 3.9 here")
def test_the_tool_works_with_the_oldest_python(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    done = the_tool(tmp_path, "verify", folder, python="python3.9")
    assert done.returncode == 0, done.stderr


def test_the_public_keys_of_the_tool_are_those_of_the_app() -> None:
    for key in signing.trusted(signing.read_keys()).values():
        assert len(base64.b64decode(key)) == 32


# --- The wall at the end of the closed network ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("to", "headers", "seen"),
    [
        ("ff02::2", (58,), False),  # the system asks for a router
        ("ff02::1:ff70:64f9", (58,), False),  # and whether its own address is free
        ("ff02::16", (0, 58), False),  # and says which groups it belongs to
        ("ff02::fb", (17,), True),  # a program looks for others in the same network
        ("ff05::2", (58,), True),  # may leave the network
        ("2001:db8::1", (58,), True),
        ("2001:db8::1", (6,), True),
    ],
)
def test_the_wall_leaves_out_only_the_search_for_neighbours(
    to: str, headers: tuple[int, ...], seen: bool
) -> None:
    first, *rest = headers
    address = ipaddress.IPv6Address(to).packed
    packet = bytes([0x60, 0, 0, 0, 0, 40, first, 1]) + bytes(16) + address
    found = wall.read(bytes(12) + b"\x86\xdd" + packet + bytes([*rest, 0]) + bytes(40))
    assert found == ({"to": to, "protocol": "IPv6"} if seen else None)
