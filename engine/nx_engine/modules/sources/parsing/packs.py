"""Where the document reader comes from: the add-on pack, or a folder of a developer."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from nx_engine.contracts.compute import Compute, PackError, PackKind, PackMissingError
from nx_engine.modules.sources.parsing.docling import Program, ReaderPack

DEVELOPER_FOLDER = "NX_DOCUMENT_READER"
"""A folder with ``bin/python`` (Docling installed) and ``models``. See docs/decisions/E08.5.md."""
MODELS = "models"
VERSION_SECONDS = 60
ENVIRONMENT = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    # Transformers would load compiled code from a public hub. The pack leaves that package out.
    "USE_HUB_KERNELS": "NO",
    "PYTHONUTF8": "1",
}


class InstalledReader:
    """The add-on pack for documents, from the ``compute`` module (E15.2)."""

    def __init__(self, compute: Callable[[], Compute]) -> None:
        self._compute = compute
        self._known: tuple[float, str] | None = None

    def version(self) -> str | None:
        # The pack has thousands of files, and `require_pack` looks at each of them.
        if self._known and time.monotonic() - self._known[0] < VERSION_SECONDS:
            return self._known[1]
        self._known = None
        try:
            version = self._compute().require_pack(PackKind.DOCUMENTS).version
        except (PackMissingError, PackError):
            return None
        self._known = time.monotonic(), version
        return version

    def start(self, arguments: Sequence[str], folder: Path, log: Path) -> Program:
        compute = self._compute()
        models = compute.require_pack(PackKind.DOCUMENTS).root / MODELS
        return compute.start_program(
            PackKind.DOCUMENTS,
            "python",
            [argument.format(models=models) for argument in arguments],
            folder=folder,
            log=log,
            used_by="Reading documents",
            environment=ENVIRONMENT,
        )


class _Process:
    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process = process

    def is_running(self) -> bool:
        return self._process.poll() is None

    def end(self) -> bool:
        self._process.kill()
        self._process.wait()
        return True


class DeveloperReader:
    """Docling in a folder of a developer, for the time before the pack is there."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def version(self) -> str | None:
        return "development"

    def start(self, arguments: Sequence[str], folder: Path, log: Path) -> Program:
        python = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        kept = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}
        with log.open("ab") as output:
            process = subprocess.Popen(
                [
                    str(self._folder / python),
                    *(argument.format(models=self._folder / MODELS) for argument in arguments),
                ],
                cwd=folder,
                # Windows takes the home folder from the second one.
                env=kept | ENVIRONMENT | {"HOME": str(folder), "USERPROFILE": str(folder)},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        return _Process(process)


def find_reader(
    compute: Callable[[], Compute], environment: Mapping[str, str] = os.environ
) -> ReaderPack:
    folder = environment.get(DEVELOPER_FOLDER)
    return DeveloperReader(Path(folder)) if folder else InstalledReader(compute)
