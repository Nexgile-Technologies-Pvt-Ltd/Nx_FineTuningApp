"""Stops a writing process at random moments, again and again. No saved row may be lost."""

import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import sqlalchemy as sa
from nx_engine.core import workspace
from nx_engine.core.modules import all_modules

HELLO = [module for module in all_modules() if module.name == "hello"]
WRITER = Path(__file__).with_name("kill_writer.py")


def write_and_kill(folder: Path, seconds: float) -> int:
    """Start the writer, stop it hard after a while, and return how many pairs it reported as saved."""
    writer = subprocess.Popen(
        [sys.executable, str(WRITER), str(folder)], stdout=subprocess.PIPE, text=True
    )
    assert writer.stdout
    first = writer.stdout.readline()
    assert first, "the start after a crash has to work without help from the user"
    time.sleep(seconds)
    writer.kill()
    rest = writer.stdout.read().splitlines(keepends=True)
    writer.wait()
    return [int(line) for line in [first, *rest] if line.endswith("\n")][-1]


def kill_often(folder: Path, times: int, seed: int) -> int:
    """Return how many pairs of rows were saved in the end."""
    chance = random.Random(seed)
    workspace.create(folder, "kill")
    pairs = 0
    for _ in range(times):
        reported = write_and_kill(folder, chance.uniform(0, 0.25))
        opened = workspace.open_workspace(folder, HELLO)
        with opened.database.read_session() as session:
            ids = list(session.scalars(sa.text("SELECT id FROM hello_greetings ORDER BY id")))
        opened.close()
        pairs = len(ids) // 2
        assert ids == [f"{number:08d}-{half}" for number in range(pairs) for half in "ab"]
        assert reported <= pairs <= reported + 1
    return pairs


def test_a_killed_engine_loses_no_saved_row(tmp_path: Path) -> None:
    assert kill_often(tmp_path / "w", times=3, seed=1) > 0


@pytest.mark.slow
def test_52_kills_at_random_moments(tmp_path: Path) -> None:
    with ThreadPoolExecutor(4) as pool:
        saved = list(pool.map(lambda n: kill_often(tmp_path / str(n), 13, seed=n), range(4)))
    # Enough kills came in the middle of the work. A slow computer saves about one pair before each of them.
    assert sum(saved) > 26
