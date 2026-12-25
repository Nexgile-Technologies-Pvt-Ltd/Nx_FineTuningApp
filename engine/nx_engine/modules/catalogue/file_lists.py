"""Writes `data/files.json`: the files of each open model in the installed catalogue.

For whoever changes `data/catalogue.json`, not for the app:

    uv run --package nx-engine python -m nx_engine.modules.catalogue.file_lists

It asks Hugging Face for each model at the commit that the catalogue names, and makes the same
checks as an import. Small files are loaded to get their SHA-256. Weights are not loaded:
Hugging Face names their SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from nx_engine.contracts.catalogue import ModelEntry, ModelKind
from nx_engine.modules.catalogue.installed import load_installed
from nx_engine.modules.catalogue.weights.look import look_at
from nx_engine.modules.catalogue.weights.source import HUGGING_FACE, Hub

RESULT = Path(__file__).parent / "data" / "files.json"


def list_files(entry: ModelEntry, hub: Hub) -> dict[str, Any]:
    """The files that the app takes, each with its size and SHA-256."""
    assert entry.repository is not None
    snapshot = hub.snapshot(entry.repository, entry.revision)
    look = look_at(snapshot, read_on=datetime.now(UTC).date())
    files: dict[str, list[int | str]] = {}
    for file in look.files:
        digest = file.sha256
        if digest is None:
            content = snapshot.small(file.name)
            if len(content) != file.size:
                raise ValueError(f"{entry.id}: “{file.name}” has another size")
            digest = hashlib.sha256(content).hexdigest()
        files[file.name] = [file.size or 0, digest]
    gaps = ", ".join(look.gaps)
    licence = look.licence.licence.name if look.licence.licence else "no licence"
    print(f"{entry.id}: {len(files)} files, {licence}, gaps: {gaps or 'none'}")  # noqa: T201
    return {"commit": snapshot.commit, "files": files}


def main() -> int:
    connect = httpx.Client  # egress: a tool for developers. The app never runs it
    hub = Hub(url=HUGGING_FACE, client=connect)
    entries = [
        entry for entry in load_installed().entries.values() if entry.kind is ModelKind.OPEN_WEIGHTS
    ]
    with ThreadPoolExecutor(4) as pool:
        lists = pool.map(lambda entry: list_files(entry, hub), entries)
        models = dict(zip((entry.id for entry in entries), lists, strict=True))
    text = json.dumps({"read_on": datetime.now(UTC).date().isoformat(), "models": models}, indent=1)
    RESULT.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
