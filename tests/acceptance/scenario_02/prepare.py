"""Loads what scenario 2 needs before the network goes off: a tiny model to train, a small teacher, and the add-on
packs that train and run models. It needs a connection, about 10 GB on the disk, and some minutes:

    uv run python tests/acceptance/scenario_02/prepare.py <folder>

What is there already is not loaded again. Nothing of it belongs in git."""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx
from nx_tasks.dev import running_engine

PACKS = {
    "model_server": "model-server.nxpack",
    "trainer_mlx" if sys.platform == "darwin" else "trainer": "trainer.nxpack",
}
KEY = "development.key"
"""A developer's computer signs the lists of the packs with a key of its own. A release brings its own signature."""

MODELS = {
    # Both are under Apache-2.0, as their pages say.
    "student": ("HuggingFaceTB/SmolLM2-135M-Instruct", "12fd25f77366fa6b3b4b768ec3050bf629380bac"),
    "teacher": ("ibm-granite/granite-4.2-3b", "4e9c275e232f10211ec88644d106a1f6a1b60e06"),
}
WANTED = (".safetensors", ".json", ".jinja", ".txt", "README.md", "LICENSE")
"""Never code and never pickle files (NFR-10). Folders inside the repository hold other formats."""


def main() -> None:
    folder = Path(sys.argv[1]).resolve()
    for name, (repository, revision) in MODELS.items():
        model(folder / name, repository, revision)
    packs(folder)


def model(folder: Path, repository: str, revision: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url="https://huggingface.co", follow_redirects=True, timeout=60) as hub:
        files = hub.get(f"/api/models/{repository}/revision/{revision}", params={"blobs": True})
        for file in files.raise_for_status().json()["siblings"]:
            name, size = file["rfilename"], file["size"]
            target = folder / name
            if "/" in name or not name.endswith(WANTED):
                continue
            if target.is_file() and target.stat().st_size == size:
                continue
            print(f"{repository}: {name}, {size / 1e6:.1f} MB", flush=True)
            with (
                hub.stream("GET", f"/{repository}/resolve/{revision}/{name}") as answer,
                target.open("wb") as out,
            ):
                for part in answer.raise_for_status().iter_bytes(1 << 20):
                    out.write(part)


def packs(folder: Path) -> None:
    """The app itself saves each pack as a file, as a user does it on a computer with a connection."""
    missing = {kind: folder / name for kind, name in PACKS.items() if not (folder / name).is_file()}
    if not missing:
        return
    with tempfile.TemporaryDirectory(prefix="nx ") as data:
        kept = Path(data) / "packs" / KEY
        if (folder / KEY).is_file():  # One key for all packs, also when one was saved another time.
            kept.parent.mkdir(parents=True)
            shutil.copy(folder / KEY, kept)
        with running_engine(Path(data)) as engine:
            headers = {"Authorization": f"Bearer {engine.token}"}
            url = f"{engine.url}/api/v1/compute"
            with httpx.Client(base_url=url, headers=headers, timeout=60) as app:
                for kind, file in missing.items():
                    save(app, kind, file)
        shutil.copy(kept, folder / KEY)


def save(app: httpx.Client, kind: str, file: Path) -> None:
    app.post(f"/packs/{kind}/save-to-file", json={"path": str(file)}).raise_for_status()
    while not file.is_file():
        time.sleep(2)
        items = app.get("/packs").json()["items"]
        state = next(item for item in items if item["kind"] == kind)
        print(kind, state["state"], state.get("progress"), flush=True)
        if state.get("reason"):
            raise SystemExit(state["reason"])


if __name__ == "__main__":
    main()
