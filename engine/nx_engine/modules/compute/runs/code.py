"""The worker's own code, as one small file beside the run.

The add-on pack holds the large libraries. The worker itself is small and belongs to this
version of the app. Python can run a ZIP file, and also with `-I`, which keeps every other
folder out (https://docs.python.org/3/library/zipapp.html). So each run gets its own copy
of the code: it resumes with the same code after an update of the app, and a GPU server
needs nothing but this file.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import nx_engine
from nx_engine.contracts.compute import ComputeError, PackKind

ENGINE = Path(nx_engine.__file__).parent
PLACES = (ENGINE / "workers", ENGINE.parents[1] / "workers")
"""In the installed app, and in the repository."""

_PACKAGES = {
    PackKind.TRAINER: ("nx_trainer", {"nx_trainer": "trainer/nx_trainer"}),
    PackKind.TRAINER_MLX: (
        "nx_mlx",
        {"nx_mlx": "mlx/nx_mlx", "nx_trainer": "trainer/nx_trainer"},
    ),
}
_START = """import runpy

runpy.run_module({name!r}, run_name="__main__", alter_sys=True)
"""
_SAME_TIME = (2026, 1, 1, 0, 0, 0)
"""The same code always gives the same file."""


def worker_code(kind: PackKind) -> bytes:
    """A ZIP file that `python -I <file> --run-dir ... --model-dir ...` runs."""
    name, packages = _PACKAGES[kind]
    files = {
        "__main__.py": _START.format(name=name).encode(),
        "nx_engine/__init__.py": b"",
        "nx_engine/contracts/__init__.py": b"",
        "nx_engine/contracts/training.py": (ENGINE / "contracts" / "training.py").read_bytes(),
    }
    for package, place in packages.items():
        folder = next((p / place for p in PLACES if (p / place).is_dir()), None)
        if folder is None:
            raise ComputeError(
                "The training worker is missing in this installation of the app.",
                next_step="Install the app again. Your data stays.",
            )
        for file in sorted(folder.rglob("*.py")):
            files[f"{package}/{file.relative_to(folder).as_posix()}"] = file.read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(zipfile.ZipInfo(path, _SAME_TIME), content)
    return buffer.getvalue()
