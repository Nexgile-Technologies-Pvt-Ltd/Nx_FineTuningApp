"""Stores a file that is larger than this process may use, and reads it back. `test_artifacts.py` starts it."""

import io
import sys
from pathlib import Path
from typing import BinaryIO, cast

import psutil
from nx_engine.core import artifacts, db

SIZE = 700 * 1024 * 1024
LIMIT = 300 * 1024 * 1024


class Endless(io.RawIOBase):
    """Gives `SIZE` bytes without ever holding them."""

    def __init__(self) -> None:
        self.left = SIZE

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        block = bytes(min(size, self.left))
        self.left -= len(block)
        return block


def peak() -> int:
    """The most memory this process has used so far. Only for systems that cannot limit it."""
    if sys.platform == "win32":
        return int(psutil.Process().memory_info().peak_wset)
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS


def main(folder: Path) -> None:
    limited = sys.platform == "linux"
    if sys.platform == "linux":
        import resource

        # On Linux the system itself refuses more. The other systems have no such limit for one process.
        resource.setrlimit(resource.RLIMIT_DATA, (LIMIT, LIMIT))
    database = db.Database(folder / "workspace.db")
    database.migrate([])
    db.use(database)
    artifacts.open_store(artifacts.FolderStore(folder / "artifacts"), folder / "incoming")
    digest = artifacts.put(cast(BinaryIO, Endless()), "weights", size=SIZE)
    assert artifacts.check(digest) == "ok"
    if not limited:
        assert peak() < LIMIT, peak()
    print(artifacts.get(digest).size)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
