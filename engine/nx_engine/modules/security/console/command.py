"""The console as text, for the time when the console itself is down.

On the machine of the team server, for example with `kubectl exec`:

    python -m nx_engine.modules.security.console.command

It needs no engine and no login. It shows what the engine wrote down last, with its age, and then
looks at the database, the storage and the folder by itself. For the desktop app, name its folder
with `--data-dir`. The exit code is 1 when something is broken.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from nx_engine import __version__
from nx_engine.core import disks, server, server_settings
from nx_engine.core.errors import AppError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.console.capacity import count
from nx_engine.modules.security.console.service import state_file
from nx_engine.modules.security.console.views import (
    ConsoleBackups,
    ConsoleCapacity,
    ConsolePart,
    ConsoleState,
)
from nx_engine.modules.security.console.watch import EVERY, TIME_LIMIT, PartState

SILENT_AFTER: Final = timedelta(seconds=2 * EVERY + TIME_LIMIT)
"""The engine of a server writes after each round. Two missed rounds mean that it stands still."""

_WORDS: Final[Mapping[PartState | None, str]] = {
    PartState.WORKS: "works",
    PartState.CARE: "look at it",
    PartState.BROKEN: "BROKEN",
    PartState.OFF: "off",
    PartState.NO_ANSWER: "NO ANSWER",
    None: "not known yet",
}
_BAD: Final = frozenset({PartState.BROKEN, PartState.NO_ANSWER})


def main(arguments: list[str] | None = None, environment: Mapping[str, str] = os.environ) -> int:
    parser = argparse.ArgumentParser(prog="console", description="The admin console as text.")
    parser.add_argument("--data-dir", type=Path, help="the data folder of the desktop app")
    chosen: Path | None = parser.parse_args(arguments).data_dir
    lines, good = [f"Nx FineTuningApp {__version__}"], True
    folder = chosen
    if folder is None:
        try:
            settings = server_settings.read(environment)
        except AppError as error:
            lines += ["", f"{error.detail} {error.next_step}"]
            good = False
        else:
            folder = settings.data_dir
            lines += ["", "Looked at now:"]
            for finding in server.check(settings):
                problem = finding.problem
                good = good and problem is None
                answer = f"NO. {problem.detail} {problem.next_step}" if problem else "yes"
                lines.append(f"  {finding.what}: {answer}")
    if folder is not None:
        text, is_fine = written_down(state_file(folder), utc_now(), is_server=chosen is None)
        lines += ["", *text]
        good = good and is_fine
    sys.stdout.write("\n".join(lines) + "\n")
    return 0 if good else 1


def written_down(file: Path, now: datetime, *, is_server: bool) -> tuple[list[str], bool]:
    """What the engine wrote down last, and whether all of it is good."""
    try:
        state = ConsoleState.model_validate_json(file.read_bytes())
    except FileNotFoundError:
        return ["The engine has not written down anything yet."], False
    except (OSError, ValueError) as error:
        return [f"The file {file} cannot be read ({type(error).__name__})."], False
    age = now - state.now
    lines = [f"The engine wrote this {_age(age)} ago. It started {_time(state.started_at)}."]
    is_silent = is_server and age > SILENT_AFTER
    if is_silent:
        lines.append(
            f"It should write every {state.ask_every_seconds} seconds, so it does not run or "
            "stands still. Look at its log, then restart it."
        )
    if state.version != __version__:
        lines.append(f"It was version {state.version}.")
    lines += ["", *_table(state.parts, now), "", *_capacity(state.capacity, now)]
    lines += _backups(state.backups)
    return lines, not is_silent and not any(part.state in _BAD for part in state.parts)


def _table(parts: list[ConsolePart], now: datetime) -> Iterator[str]:
    wide = max((len(part.title) for part in parts), default=0)
    for part in parts:
        answered = f" ({_age(now - part.answered_at)} ago)" if part.answered_at else ""
        yield f"{part.title:<{wide}}  {_WORDS[part.state]:<13}  {part.says or ''}{answered}"
        if part.next_step and part.state is not PartState.OFF:
            yield f"{'':<{wide}}  {'':<13}  {part.next_step}"
        if (last := part.last_problem) and part.state not in _BAD:
            yield f"{'':<{wide}}  {'':<13}  Last problem, {_time(last.at)}: {last.says}"


def _capacity(found: ConsoleCapacity | None, now: datetime) -> Iterator[str]:
    if found is None:
        yield "GPU memory: not known yet."
        return
    for gpu in found.gpus:
        yield (
            f"{gpu.name}: {_size(gpu.used_bytes)} of {_size(gpu.total_bytes)} used, "
            f"{_size(gpu.free_bytes)} free ({_age(now - found.measured_at)} ago)"
        )
    if found.runs_at_work is not None and found.runs_waiting is not None:
        yield f"Training runs: {found.runs_at_work} at work, {found.runs_waiting} waiting."


def _backups(found: ConsoleBackups | None) -> Iterator[str]:
    if found is None:
        yield "Backups: not known, because the workspace is not open."
        return
    copies = "" if found.count is None else f"{count(found.count, 'copy', 'copies')}, "
    last = f"{copies}the last one {_time(found.last_at)}. "
    yield f"Backups: {last if found.last_at else ''}{found.says}"
    if found.tested_at:
        yield f"Last test: {_time(found.tested_at)}, {'good' if found.test_was_good else 'FAILED'}."


def _size(size: int | None) -> str:
    return "?" if size is None else disks.size_text(size)


def _time(at: datetime | None) -> str:
    return f"{at:%Y-%m-%d %H:%M} UTC" if at else "never"


def _age(age: timedelta) -> str:
    seconds = max(0, int(age.total_seconds()))
    for unit, size in (("day", 86_400), ("hour", 3_600), ("minute", 60)):
        if seconds >= size:
            return count(seconds // size, unit, f"{unit}s")
    return count(seconds, "second", "seconds")


if __name__ == "__main__":
    raise SystemExit(main())
