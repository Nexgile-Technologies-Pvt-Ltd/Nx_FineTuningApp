"""Measures what encryption costs, with and without it, side by side on one disk.

    uv run python -m nx_engine.modules.security.tests.measure_encryption [folder] [--size-mb 1024]

The rows and files are random and made up. Files are read right after they were written, so the
system may still have them in memory. That shows the largest share that encryption can take.
"""

from __future__ import annotations

import argparse
import os
import platform
import random
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from nx_engine.modules.security.encryption import database
from nx_engine.modules.security.encryption.files import EncryptedWriter, open_file
from nx_engine.modules.security.encryption.keys import WorkspaceKey

ROWS = 100_000
PIECE = 1024 * 1024


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--size-mb", type=int, default=1024)
    args = parser.parse_args()
    print(f"{platform.platform()}, {_processor()}, {os.cpu_count()} cores")
    print(f"SQLCipher {database.check_library()}, Python {sys.version.split()[0]}\n")
    print(f"{'':48}{'plain':>12}{'encrypted':>12}")
    with tempfile.TemporaryDirectory(dir=args.folder) as name:
        folder = Path(name)
        key = WorkspaceKey.new()
        _show(_database(folder / "plain.db", None), _database(folder / "encrypted.db", key))
        _show(_files(folder, None, args.size_mb), _files(folder, key, args.size_mb))


def _show(plain: dict[str, float], encrypted: dict[str, float]) -> None:
    for name, value in plain.items():
        print(f"{name:48}{value:12,.2f}{encrypted[name]:12,.2f}")


def _database(path: Path, key: WorkspaceKey | None) -> dict[str, float]:
    chance = random.Random(1)
    rows = [(n, chance.randbytes(500).hex()) for n in range(ROWS)]
    result = {}
    with closing(_open(path, key)) as connection:
        connection.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT)")

        def write() -> None:
            connection.execute("BEGIN IMMEDIATE")
            connection.executemany("INSERT INTO notes VALUES (?, ?)", rows)
            connection.execute("COMMIT")

        result["write 100,000 rows of 1 kB at once (s)"] = _time(write)

        def save(number: int) -> float:
            return _time(
                lambda: connection.execute(
                    "INSERT INTO notes VALUES (?, ?)", (ROWS + number, "x" * 1000)
                )
            )

        single = statistics.median(save(number) for number in range(300))
        result["save one row, flushed to the disk (ms, median)"] = single * 1000
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    with closing(_open(path, key)) as connection:
        read = "SELECT sum(length(text)) FROM notes"
        result["read all rows (s)"] = _time(lambda: connection.execute(read).fetchall())
        places = [chance.randrange(ROWS) for _ in range(20_000)]

        def pick() -> None:
            for place in places:
                connection.execute("SELECT text FROM notes WHERE id = ?", (place,)).fetchone()

        result["read one row by its ID (µs)"] = _time(pick) / len(places) * 1e6
    result["open the database (ms, median)"] = 1000 * statistics.median(
        _time(lambda: _open(path, key).close()) for _ in range(30)
    )
    return result


def _open(path: Path, key: WorkspaceKey | None) -> Any:
    connection = database.connect(path, key)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    return connection


def _files(folder: Path, key: WorkspaceKey | None, size: int) -> dict[str, float]:
    path = folder / "file"
    piece = random.Random(2).randbytes(PIECE)
    secret = key.derive("files") if key else b""

    def write() -> None:
        with path.open("wb") as target:
            writer = EncryptedWriter(target, key=secret) if key else target
            for _ in range(size):
                writer.write(piece)
            if isinstance(writer, EncryptedWriter):
                writer.finish("file")
            target.flush()
            os.fsync(target.fileno())

    def read() -> None:
        with _reader(path, secret) as source:
            while source.read(PIECE):
                pass

    def jump() -> None:
        chance = random.Random(3)
        with _reader(path, secret) as source:
            for _ in range(2000):
                source.seek(chance.randrange(size * PIECE))
                source.read(4096)

    result = {
        f"write a file of {size:,} MB (MB/s)": size / _time(write),
        f"read a file of {size:,} MB (MB/s)": size / _time(read),
        "read 4 kB at any place in it (µs)": _time(jump) / 2000 * 1e6,
    }
    path.unlink()
    return result


def _reader(path: Path, secret: bytes) -> Any:
    source = path.open("rb")
    return open_file(source, key=secret, name="file") if secret else source


def _time(call: Callable[[], object]) -> float:
    start = time.perf_counter()
    call()
    return time.perf_counter() - start


def _processor() -> str:
    try:
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        return next(line.split(":")[1].strip() for line in lines if line.startswith("model name"))
    except (OSError, StopIteration):
        return platform.processor() or "unknown processor"


if __name__ == "__main__":
    main()
