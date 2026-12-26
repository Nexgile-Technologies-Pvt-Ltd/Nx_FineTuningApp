"""The record of a release: each file with its digest, the commit it was built from, and the run
that built it. It is signed, so anybody can go from an installer back to the source."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nx_engine.modules.security.supply import bill, signing
from nx_engine.modules.security.supply.parts import ROOT

SCHEMA = "nx.release/v1"
RECORD = "release.json"
SIGNATURE = f"{RECORD}.sig"
BILL = "Nx-FineTuningApp-packs-and-models.cdx.json"


class ReleaseError(Exception):
    """The release cannot be made, or a file does not belong to it."""


@dataclass(frozen=True, slots=True)
class Build:
    commit: str
    run: str | None
    """The address of the run on GitHub. None on the computer of a developer."""


def this_build(environment: Mapping[str, str] = os.environ, root: Path = ROOT) -> Build:
    commit = _git(root, "rev-parse", "HEAD")
    if changed := _git(root, "status", "--porcelain", "--untracked-files=no"):
        raise ReleaseError(
            f"These files differ from the commit, so nobody could trace it:\n{changed}"
        )
    run = None
    if environment.get("GITHUB_ACTIONS") == "true":
        run = (
            f"{environment['GITHUB_SERVER_URL']}/{environment['GITHUB_REPOSITORY']}/actions/runs/"
            f"{environment['GITHUB_RUN_ID']}/attempts/{environment['GITHUB_RUN_ATTEMPT']}"
        )
    return Build(commit, run)


def _git(root: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True)
    if done.returncode:
        raise ReleaseError(f"git could not say which commit this is: {done.stderr.strip()}")
    return done.stdout.strip()


def make(
    folder: Path,
    version: str,
    build: Build,
    now: datetime,
    *,
    checked: Mapping[str, Any],
    private: Ed25519PrivateKey | None,
    keys: list[signing.PublicKey],
) -> Path:
    """Write the bill of the packs and models, the record and its signature into the folder.

    `checked` says what was looked at before: known holes, licences, malware. Without a key it
    is a test build, and the record says so."""
    test = private is None
    if not test and build.run is None:
        raise ReleaseError("A release is built by GitHub, so that its run can be looked up.")
    for old in (RECORD, SIGNATURE, BILL):
        (folder / old).unlink(missing_ok=True)
    _write(folder / BILL, bill.models_and_packs(version, build.commit, now))
    files = [
        {"name": name, "size": path.stat().st_size, "sha256": _digest(path)}
        for name, path in _files(folder)
    ]
    if len(files) < 2:
        raise ReleaseError(f"There is no release file in {folder}.")
    record = folder / RECORD
    _write(
        record,
        {
            "schema": SCHEMA,
            "product": "Nx FineTuningApp",
            "version": version,
            "test_build": test,
            "commit": build.commit,
            "build_run": build.run,
            "built_at": now.isoformat(timespec="seconds"),
            "checked": dict(checked),
            "files": files,
        },
    )
    if private is not None:
        (folder / SIGNATURE).write_bytes(signing.sign(record.read_bytes(), private, keys))
    return record


@dataclass(frozen=True, slots=True)
class Verified:
    record: Mapping[str, Any]
    key: str | None
    """None: a test build without a signature."""
    files: Sequence[str]


def verify(folder: Path, trusted: Mapping[str, str], *, allow_test: bool = False) -> Verified:
    """Check the signature first, then each file that lies in the folder. Raises ReleaseError.

    One installer beside the record is enough. A file that the record does not name is refused."""
    try:
        content = (folder / RECORD).read_bytes()
        signature = (folder / SIGNATURE).read_bytes() if (folder / SIGNATURE).exists() else None
    except OSError as error:
        raise ReleaseError(f"The record of the release cannot be read: {error}") from error
    key = None
    if signature is not None:
        try:
            key = signing.verify(content, signature, trusted)
        except signing.SigningError as error:
            raise ReleaseError(str(error)) from error
    try:
        record = json.loads(content)
        listed = {entry["name"]: entry for entry in record["files"]}
        if record["schema"] != SCHEMA:
            raise ValueError(record["schema"])
    except (ValueError, KeyError, TypeError) as error:
        raise ReleaseError("The record of the release has another form.") from error
    if key is None and not (allow_test and record.get("test_build")):
        raise ReleaseError("The record of this release is not signed.")
    found = _files(folder)
    for name, path in found:
        entry = listed.get(name)
        if entry is None:
            raise ReleaseError(f"“{name}” does not belong to this release.")
        if path.stat().st_size != entry["size"] or _digest(path) != entry["sha256"]:
            raise ReleaseError(f"“{name}” is not the file that was built. Do not open it.")
    if not found:
        raise ReleaseError("There is no release file beside the record.")
    return Verified(record, key, [name for name, _ in found])


def _files(folder: Path) -> list[tuple[str, Path]]:
    """Also in subfolders, such as one for each system. Not what is only a step of the build."""
    # Windows would sort paths without a look at capital letters, and the list has to be the same everywhere.
    files = sorted(
        (path.relative_to(folder).as_posix(), path) for path in folder.rglob("*") if path.is_file()
    )
    return [(name, path) for name, path in files if name not in (RECORD, SIGNATURE)]


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write(path: Path, data: Mapping[str, Any]) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
