"""`collect` runs the proofs and writes a report. `table` writes the page in `docs/assurance`."""

from __future__ import annotations

import argparse
import platform
import sys
from datetime import UTC, datetime

from nx_engine.modules.security.assurance import controls, report

RUNS = controls.ROOT / ".nx" / "assurance" / "runs.json"
REPORT = RUNS.with_name("report.md")
TABLE = controls.FOLDER / "controls.md"


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nx_engine.modules.security.assurance", description=(__doc__ or "").strip()
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="run all named tests, then write the report")
    commands.add_parser("report", help="write the report again, with the results of the last run")
    commands.add_parser("table", help="write docs/assurance/controls.md again")
    command = parser.parse_args(arguments).command
    try:
        editions, found = controls.read()
    except controls.ControlsError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    now = datetime.now(UTC)
    if command == "table":
        TABLE.write_text(report.table(editions, found), encoding="utf-8", newline="\n")
        return 0
    if command == "collect":
        report.save(report.collect(found, now, platform.platform(terse=True)), RUNS)
    runs = report.load(RUNS)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(report.report(editions, found, runs, now), encoding="utf-8", newline="\n")
    states = [report.state(control, runs, now) for control in found]
    sys.stdout.write(
        f"{REPORT}: {len(found)} controls, {states.count('has a proof')} with a full proof, "
        f"{states.count('FAILED')} failed.\n"
    )
    return 1 if "FAILED" in states else 0


if __name__ == "__main__":
    raise SystemExit(main())
