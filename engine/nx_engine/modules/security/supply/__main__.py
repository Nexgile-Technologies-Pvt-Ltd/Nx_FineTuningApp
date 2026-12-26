"""The commands for developers and the release build. See docs/decisions/E20.5.md."""

from __future__ import annotations

import argparse
import getpass
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_tasks import licences as rules

from nx_engine.contracts.security import ScanFailedError, UnsafeFileError
from nx_engine.modules.security import licences
from nx_engine.modules.security.scanner.antivirus import ClamAv, Defender
from nx_engine.modules.security.supply import check as checks
from nx_engine.modules.security.supply import collect, decisions, release, signing
from nx_engine.modules.security.supply.collect import CollectError
from nx_engine.modules.security.supply.parts import (
    CATALOGUE,
    ENGINE_BUILD,
    PACKS,
    ROOT,
    Part,
    all_parts,
)
from nx_engine.modules.security.supply.release import ReleaseError
from nx_engine.modules.security.supply.signing import SigningError
from nx_engine.modules.security.supply.sources import Sources, web_client

FAILED = 1
NOT_CHECKED = 2


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nx_engine.modules.security.supply", description=(__doc__ or "").strip()
    )
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("check", help="look for known holes and licences that we cannot use")
    one.add_argument("--release", action="store_true", help="with the stricter rules of a release")
    one.add_argument("--base", default="origin/main", help="what is on `main` already")
    one.add_argument("--all", action="store_true", help="also show what stops nothing")
    one.set_defaults(
        run=lambda it: _check(release=it.release, base=it.base, everything=it.all),
    )

    one = commands.add_parser("scan", help="ask the antivirus program about files or folders")
    one.add_argument("paths", nargs="+", type=Path)
    one.set_defaults(run=lambda it: _scan(it.paths))

    one = commands.add_parser("record", help="check a finished release, then record and sign it")
    one.add_argument("folder", type=Path, help="holds only the files that will be published")
    one.add_argument("--version", required=True)
    one.add_argument("--unpacked", nargs="*", type=Path, default=[], help="scan these folders too")
    one.add_argument("--test-build", action="store_true", help="without a key, and it says so")
    one.set_defaults(run=lambda it: _record(it.folder, it.version, it.unpacked, it.test_build))

    one = commands.add_parser("verify", help="check the files of a release, and trace them back")
    one.add_argument("folder", type=Path)
    one.add_argument("--test-build", action="store_true", help="accept one without a signature")
    one.set_defaults(run=lambda it: _verify(it.folder, it.test_build))

    one = commands.add_parser(
        "licences", help="write the licences for “About” into the engine folder of an installer"
    )
    one.add_argument("packages", type=Path, help="the folder `site-packages` of that engine")
    one.add_argument("--server", action="store_true", help="for the image of the team server")
    one.set_defaults(run=lambda it: _licences(it.packages, it.server))

    one = commands.add_parser("sign-packs", help="sign the lists of the packs, before packaging")
    one.set_defaults(run=lambda _it: _sign_packs())

    one = commands.add_parser(
        "new-key", help="make a signing key. Read the plan for the keys first"
    )
    one.add_argument("--out", required=True, type=Path, help="where the encrypted private key goes")
    one.set_defaults(run=lambda it: _new_key(it.out))

    options = parser.parse_args(arguments)
    try:
        code: int = options.run(options)
    except (
        CollectError,
        SigningError,
        ReleaseError,
        UnsafeFileError,
        decisions.DecisionError,
    ) as error:
        _say(str(error))
        return FAILED
    return code


def _check(*, release: bool, base: str, everything: bool) -> int:
    result = _look(base)
    _show(result, release=release, everything=everything)
    if result.not_checked:
        return NOT_CHECKED
    return 0 if result.passes(release=release) else FAILED


def _look(base: str) -> checks.Result:
    with web_client() as client:
        return checks.check(
            all_parts(),
            Sources(client, ROOT / ".nx" / "supply" / "licences.json"),
            rules,
            decisions.read(),
            datetime.now(UTC),
            known=parts_of(base),
        )


def _scan(paths: list[Path]) -> int:
    """Raises ScanFailedError when this computer has no antivirus program: then nobody looked."""
    program = Defender.find() if sys.platform == "win32" else ClamAv.find(_clamav_database())
    if program is None:
        raise ScanFailedError("There is no ClamAV or Microsoft Defender on this computer.")
    files = [file for path in paths for file in _files_in(path)]
    if not files:
        raise ScanFailedError("There is no file to look at.")
    program.scan(files)
    _say(f"{program.name} looked at {len(files)} files and found nothing.")
    return 0


def _clamav_database() -> Path | None:
    folder = os.environ.get("NX_CLAMAV_DATABASE")
    return Path(folder) if folder else None


def _files_in(path: Path) -> list[Path]:
    if not path.exists():
        raise ScanFailedError(f"{path} does not exist.")
    if path.is_file():
        return [path]
    return [file for file in sorted(path.rglob("*")) if file.is_file() and not file.is_symlink()]


def _record(folder: Path, version: str, unpacked: list[Path], test: bool) -> int:
    build = release.this_build()
    keys, private = signing.read_keys(), None if test else _signing_key()
    result = _look(build.commit)
    _show(result, release=True, everything=False)
    if not test and not result.passes(release=True):
        return NOT_CHECKED if result.not_checked else FAILED
    try:
        _scan([folder, *unpacked])
        malware = "nothing found"
    except ScanFailedError as error:
        if not test:
            raise
        malware = f"not checked: {error}"
    checked = {
        "parts": result.counted,
        "passed": result.passes(release=True),
        "not_checked": list(result.not_checked),
        "malware": malware,
    }
    now = datetime.now(UTC)
    record = release.make(folder, version, build, now, checked=checked, private=private, keys=keys)
    _say(f"Wrote {record}{' without a signature, for a test build' if test else ' and signed it'}.")
    return 0


def _verify(folder: Path, test: bool) -> int:
    found = release.verify(folder, signing.trusted(signing.read_keys()), allow_test=test)
    record = found.record
    _say(f"Version {record['version']}, signed with {found.key or 'nothing: a test build'}")
    _say(f"  commit     {record['commit']}")
    _say(f"  build run  {record['build_run'] or 'a developer’s computer'}")
    for name in found.files:
        _say(f"  unchanged  {name}")
    return 0


def _licences(packages: Path, server: bool) -> int:
    file = packages / licences.FILE.relative_to(Path(licences.__file__).parents[3])
    if not file.parent.is_dir():
        raise CollectError(f"The engine is not in {packages}. Install it there first.")
    found = collect.notices(packages=packages, window=not server)
    licences.write(found, file)
    _say(f"{file} names {len(found.parts)} parts with their licences.")
    return 0


def _sign_packs() -> int:
    """Beside each list, and the public keys for the app, as E15.2 describes. The results go into the
    installer and never into git."""
    keys, private = signing.read_keys(), _signing_key()
    lists = sorted((ROOT / PACKS).glob("*-*.json"))
    for file in lists:
        signature = signing.sign(file.read_bytes(), private, keys)
        file.with_name(f"{file.name}.sig").write_bytes(signature)
    text = json.dumps(signing.trusted(keys), indent=2) + "\n"
    (ROOT / PACKS / "keys.json").write_text(text, encoding="utf-8", newline="\n")
    _say(f"Signed {len(lists)} lists.")
    return 0


def _signing_key() -> Ed25519PrivateKey:
    """From the protected environment of the release build. Never from a file in the repository."""
    pem, password = os.environ.get("NX_RELEASE_KEY"), os.environ.get("NX_RELEASE_KEY_PASSWORD")
    if not pem or not password:
        raise SigningError("NX_RELEASE_KEY and NX_RELEASE_KEY_PASSWORD are not set.")
    return signing.open_key(pem.encode(), password)


def _new_key(out: Path) -> int:
    if out.resolve().is_relative_to(ROOT):
        raise SigningError("Do not put a private key into the repository.")
    password = os.environ.get("NX_RELEASE_KEY_PASSWORD") or getpass.getpass("Password: ")
    pem, name, public = signing.new_key(password)
    with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(pem)
    entry = {
        "id": name,
        "ed25519": public,
        "role": "spare",
        "since": f"{datetime.now(UTC):%Y-%m-%d}",
    }
    _say(f"The private key is in {out}. For keys.json:\n{json.dumps(entry, indent=2)}")
    return 0


def parts_of(commit: str) -> list[Part]:
    """What an earlier commit used. Empty when git does not know the commit, so all counts as new."""
    paths = [
        "uv.lock",
        "pnpm-lock.yaml",
        "workers",
        *(it.as_posix() for it in (ENGINE_BUILD, PACKS, CATALOGUE)),
    ]
    listed = subprocess.run(
        ["git", "ls-tree", "--name-only", commit, "--", *paths],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    found = listed.stdout.splitlines()
    if listed.returncode or not {"uv.lock", "pnpm-lock.yaml"} <= set(found):
        return []
    done = subprocess.run(
        ["git", "archive", "--format=tar", commit, "--", *found], cwd=ROOT, capture_output=True
    )
    if done.returncode:
        return []
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            archive.extractall(folder, filter="data")
        return all_parts(Path(folder))


def _show(result: checks.Result, *, release: bool, everything: bool) -> None:
    for reason in result.not_checked:
        _say(f"NOT CHECKED. {reason}")
    groups = {
        checks.Stops.PUSH: "Stops this change",
        checks.Stops.RELEASE: "Stops a release",
        checks.Stops.NOTHING: "Good to know",
    }
    for stops, title in groups.items():
        found = [finding for finding in result.findings if finding.stops is stops]
        if not found or (stops is checks.Stops.NOTHING and not everything):
            continue
        _say(f"\n{title} ({len(found)}):")
        for about in dict.fromkeys(finding.about for finding in found):
            _say(f"  {about}")
            for finding in found:
                if finding.about == about:
                    _say(f"    {finding.text}")
    if any("seven days ago" in it.text for it in result.findings):
        _say(f"\nVersions younger than seven days: {checks.WAITING_HINT}")
    counts = [sum(it.stops is stops for it in result.findings) for stops in groups]
    if result.not_checked:
        verdict = "The check is not complete, so it does not pass. Try again with a network."
    elif result.passes(release=release):
        verdict = "Passed" if release else "Passed for this change"
    else:
        verdict = "Failed"
    _say(
        f"\n{verdict}. {result.counted} parts: {counts[0]} findings stop this change, {counts[1]} "
        f"stop a release, {counts[2]} are only good to know{'' if everything else ' (--all)'}."
    )


def _say(text: str) -> None:
    print(text)  # noqa: T201 - a command


if __name__ == "__main__":
    sys.exit(main())
