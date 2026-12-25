"""Builds the images that the tests of the chart use: `python server/tests/build.py`.

Then give them to the cluster, for example with `kind load docker-image nx-server:dev nx-server:next nx-server:broken`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parents[1]


def build(tag: str, file: Path, folder: Path, *more: str) -> None:
    """Build one image."""
    command = ["docker", "build", "-f", str(file), "-t", f"nx-server:{tag}", *more, str(folder)]
    subprocess.run(command, check=True)


if __name__ == "__main__":
    build("dev", ROOT / "server/Dockerfile", ROOT, *os.environ.get("NX_BUILD_ARGS", "").split())
    for tag, step in {"next": "works", "broken": "fails"}.items():
        build(tag, HERE / "next.Dockerfile", HERE, "--build-arg", f"STEP={step}")
