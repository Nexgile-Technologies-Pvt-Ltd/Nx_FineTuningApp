"""Writes the made-up documents of scenario 11: `python rules.py <empty folder>`.

Each is a PDF with two pages from scenario 1. It prints the department of each file, as JSON.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scenario_01"))
documents = importlib.import_module("documents")

COUNT = 15
"""Three for each department."""


def main(folder: Path) -> None:
    departments = {}
    for number in range(COUNT):
        guide = documents.guide(number)
        name = f"{guide.title}.pdf"
        (folder / name).write_bytes(documents.as_pdf(guide))
        departments[name] = guide.department
    print(json.dumps(departments))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
