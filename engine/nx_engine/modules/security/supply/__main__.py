"""The commands for developers and the release build. See docs/decisions/E20.5.md."""

from __future__ import annotations

import argparse
import io
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from nx_tasks import licences as rules

from nx_engine.modules.security.supply import check as checks
from nx_engine.modules.security.supply import decisions
from nx_engine.modules.security.supply.parts import (
    CATALOGUE,
    ENGINE_BUILD,
    PACKS,
    ROOT,
    Part,
    all_parts,
)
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
    options = parser.parse_args(arguments)
    return _check(release=options.release, base=options.base, everything=options.all)


def _check(*, release: bool, base: str, everything: bool) -> int:
    try:
        decided = decisions.read()
    except decisions.DecisionError as error:
        _say(str(error))
        return FAILED
    with web_client() as client:
        result = checks.check(
            all_parts(),
            Sources(client, ROOT / ".nx" / "supply" / "licences.json"),
            rules,
            decided,
            datetime.now(UTC),
            known=parts_of(base),
        )
    _show(result, release=release, everything=everything)
    if result.not_checked:
        return NOT_CHECKED
    return 0 if result.passes(release=release) else FAILED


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
