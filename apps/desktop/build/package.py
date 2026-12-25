"""Builds the installers for one system.

    uv run python apps/desktop/build/package.py                    # for this computer
    uv run python apps/desktop/build/package.py --target win-x64   # from Linux, macOS or Windows
    uv run python apps/desktop/build/package.py --sign             # needs the certificates
    uv run python apps/desktop/build/package.py --as-version 9.9.9 # a later version, to try an upgrade

The result is in `apps/desktop/dist/installers/<target>`, or `<target>-<version>`: the installers, `SHA256SUMS.txt` and a list of
everything inside them (`*.cdx.json`, CycloneDX). Without `--sign` it is a test build. Its file
names and its window say that it is not signed.

macOS installers need a Mac, because only Apple's tools make a DMG and sign.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import sbom

import engine

ROOT = engine.ROOT
DESKTOP = engine.DESKTOP

SYSTEM = {"win-x64": "--win", "mac-arm64": "--mac", "linux-x64": "--linux"}
KINDS = {".exe", ".dmg", ".zip", ".pkg", ".AppImage", ".deb", ".rpm"}

NEEDED_TO_SIGN = {
    "win-x64": (
        "NX_PUBLISHER",
        "NX_AZURE_ENDPOINT",
        "NX_AZURE_ACCOUNT",
        "NX_AZURE_PROFILE",
        "AZURE_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_CLIENT_SECRET",
    ),
    "mac-arm64": (
        "NX_MAC_IDENTITY",
        "CSC_LINK",
        "CSC_KEY_PASSWORD",
        "APPLE_API_KEY",
        "APPLE_API_KEY_ID",
        "APPLE_API_ISSUER",
        # The package for all users needs a certificate of its own, "Developer ID Installer".
        "CSC_INSTALLER_LINK",
        "CSC_INSTALLER_KEY_PASSWORD",
    ),
    "linux-x64": (),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--target", choices=sorted(engine.TARGETS), default=engine.this_computer())
    parser.add_argument("--sign", action="store_true", help="Sign with the company's certificates")
    parser.add_argument("--only", nargs="+", metavar="KIND", help="for example: AppImage deb")
    parser.add_argument("--keep-engine", action="store_true", help="Use the engine built before")
    parser.add_argument("--as-version", metavar="VERSION", help="The same app with this number")
    options = parser.parse_args()
    target: str = options.target
    version: str | None = options.as_version

    if target == "mac-arm64" and sys.platform != "darwin":
        raise SystemExit("The installer for macOS has to be built on a Mac.")
    missing = [name for name in NEEDED_TO_SIGN[target] if not os.environ.get(name)]
    if options.sign and missing:
        raise SystemExit(f"Signing for {target} needs these variables: {', '.join(missing)}.")
    if options.sign and version:
        raise SystemExit("A version that is made up is never signed.")

    if not options.keep_engine:
        engine.main(["--target", target])
    pnpm("exec", "electron-vite", "build")
    out = DESKTOP / "dist" / "installers" / (f"{target}-{version}" if version else target)
    shutil.rmtree(out, ignore_errors=True)
    # The DEB is packed with `xz`, which uses one processor unless it is told otherwise.
    env = {"NX_SIGN": "1" if options.sign else "0", "XZ_DEFAULTS": "--threads=0"}
    more = []
    if version:
        changed = out / "engine"
        shutil.copytree(DESKTOP / "dist" / "engine" / target, changed, symlinks=True)
        engine.write_records(target, changed, version)
        env["NX_ENGINE_FOLDER"] = str(changed)
        more = [f"--config.extraMetadata.version={version}"]
    build(target, out, *(options.only or ()), *more, env=env)
    if target == "win-x64":
        # The one for all users has the same files, which are signed already.
        ready = ("--prepackaged", str(out / "win-unpacked"))
        build(target, out, *ready, *more, env={**env, "NX_ALL_USERS": "1"})
    shutil.rmtree(out / "engine", ignore_errors=True)
    installers = sorted(file for file in out.iterdir() if file.suffix in KINDS)
    if not installers:
        raise SystemExit("electron-builder made no installer.")
    sbom.write(out / f"Nx-FineTuningApp-{target}.cdx.json", target)
    write_digests(out)
    for file in installers:
        engine.say(f"{file.stat().st_size / 1e6:7.0f} MB  {file.relative_to(ROOT)}")


def build(target: str, out: Path, *args: str, env: dict[str, str]) -> None:
    pnpm(
        *("exec", "electron-builder", SYSTEM[target], *args),
        *("--config", "build/electron-builder.mjs"),
        f"--config.directories.output={out.relative_to(DESKTOP).as_posix()}",
        *("--publish", "never"),
        env=env,
    )


def pnpm(*args: str, env: dict[str, str] | None = None) -> None:
    program = shutil.which("pnpm")
    if program is None:
        raise SystemExit("pnpm is missing. Run `uv run nx setup` first.")
    subprocess.run([program, *args], cwd=DESKTOP, env={**os.environ, **(env or {})}, check=True)


def write_digests(folder: Path) -> None:
    """In the form that `sha256sum --check` and PowerShell's `Get-FileHash` users know."""
    lines = []
    for file in sorted(folder.iterdir()):
        if file.suffix in KINDS or file.name.endswith(".cdx.json"):
            with file.open("rb") as stream:
                lines.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {file.name}\n")
    (folder / "SHA256SUMS.txt").write_text("".join(lines), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
