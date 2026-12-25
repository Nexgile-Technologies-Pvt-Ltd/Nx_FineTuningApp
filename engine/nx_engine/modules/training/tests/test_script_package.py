"""The package of a custom script (TRN-16): what the engine unpacks and checks before a run."""

from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Mapping
from pathlib import Path

import pytest

from nx_engine.contracts.training import (
    ScriptError,
    check_package,
    file_digest,
    package_digest,
    unpack_package,
)

MANIFEST = 'name = "Made-up trainer"\nentry = "train.py"\n'


def zip_of(place: Path, files: Mapping[str, bytes | str], *, links: tuple[str, ...] = ()) -> Path:
    path = place / "package.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "/etc/passwd")
    return path


def refusal(place: Path, files: Mapping[str, bytes | str], **options: tuple[str, ...]) -> str:
    with pytest.raises(ScriptError) as error:
        unpack_package(zip_of(place, files, **options), place / "out")
    return error.value.detail


def test_a_good_package_is_unpacked_and_has_one_digest(tmp_path: Path) -> None:
    files = {"nx_script.toml": MANIFEST, "train.py": "print('hi')\n", "lib/helper.py": ""}
    manifest = unpack_package(zip_of(tmp_path, files), tmp_path / "out")
    assert (manifest.name, manifest.entry, manifest.gpus, manifest.silence_minutes) == (
        "Made-up trainer",
        "train.py",
        1,
        15,
    )
    digest = package_digest(tmp_path / "out")
    assert digest.startswith("sha256:")
    (tmp_path / "out" / "lib" / "helper.py").write_text("changed")
    assert package_digest(tmp_path / "out") != digest


@pytest.mark.parametrize("name", ["../escape.py", "/etc/cron.d/job", "a/../../b.py", "C:/x.py"])
def test_a_name_outside_the_package_is_refused(tmp_path: Path, name: str) -> None:
    assert "outside the package" in refusal(tmp_path, {"nx_script.toml": MANIFEST, name: ""})
    assert not (tmp_path / "escape.py").exists()


def test_a_link_in_the_package_is_refused(tmp_path: Path) -> None:
    detail = refusal(tmp_path, {"nx_script.toml": MANIFEST, "train.py": ""}, links=("data",))
    assert "link" in detail


def test_a_package_without_a_manifest_or_entry_is_refused(tmp_path: Path) -> None:
    assert "nx_script.toml" in refusal(tmp_path, {"train.py": ""})
    other = tmp_path / "other"
    other.mkdir()
    assert "entry point" in refusal(other, {"nx_script.toml": MANIFEST})


def test_a_wrong_manifest_names_its_fields(tmp_path: Path) -> None:
    text = MANIFEST + "gpus = 99\nnetwork = true\n"
    detail = refusal(tmp_path, {"nx_script.toml": text, "train.py": ""})
    assert "gpus" in detail and "network" in detail


def test_a_newer_package_format_is_refused(tmp_path: Path) -> None:
    text = 'schema = "nx.script/v9"\n' + MANIFEST
    assert "nx.script/v9" in refusal(tmp_path, {"nx_script.toml": text, "train.py": ""})


def test_a_package_that_is_not_a_zip_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "package.zip"
    path.write_bytes(b"not a zip")
    with pytest.raises(ScriptError, match="not a zip"):
        unpack_package(path, tmp_path / "out")


def wheel_bytes(name: str, version: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{name}/__init__.py", "")
    return buffer.getvalue()


def test_each_wheel_must_be_the_one_that_the_manifest_names(tmp_path: Path) -> None:
    wheel = wheel_bytes("madeup", "1.0")
    good = tmp_path / "good"
    good.mkdir()
    (good / "madeup-1.0-py3-none-any.whl").write_bytes(wheel)
    digest = file_digest(good / "madeup-1.0-py3-none-any.whl")
    entry = (
        '[[wheels]]\nname = "madeup"\nversion = "{v}"\n'
        'file = "wheels/madeup-1.0-py3-none-any.whl"\nsha256 = "{d}"\n'
    )
    files: dict[str, bytes | str] = {
        "train.py": "",
        "wheels/madeup-1.0-py3-none-any.whl": wheel,
    }
    ok = MANIFEST + entry.format(v="1.0", d=digest)
    manifest = unpack_package(zip_of(good, {**files, "nx_script.toml": ok}), good / "out")
    assert [w.name for w in manifest.wheels] == ["madeup"]
    wrong_digest = MANIFEST + entry.format(v="1.0", d="sha256:" + "0" * 64)
    place = tmp_path / "digest"
    place.mkdir()
    assert "not the file" in refusal(place, {**files, "nx_script.toml": wrong_digest})
    wrong_version = MANIFEST + entry.format(v="2.0", d=digest)
    place = tmp_path / "version"
    place.mkdir()
    assert "is not madeup 2.0" in refusal(place, {**files, "nx_script.toml": wrong_version})


def test_check_package_finds_a_link_that_appeared_later(tmp_path: Path) -> None:
    unpack_package(zip_of(tmp_path, {"nx_script.toml": MANIFEST, "train.py": ""}), tmp_path / "o")
    (tmp_path / "o" / "secrets").symlink_to("/etc")
    with pytest.raises(ScriptError, match="link"):
        check_package(tmp_path / "o")
