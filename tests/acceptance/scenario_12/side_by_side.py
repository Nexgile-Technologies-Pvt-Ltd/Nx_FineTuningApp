"""Puts the results of the acceptance scenarios on several computers side by side (#215).

uv run python tests/acceptance/scenario_12/side_by_side.py results/Linux results/Windows results/macOS

Each folder holds the `.json` files that were in `.nx/acceptance` of one computer, and its name is the head of the
column. The table goes to standard output, as Markdown.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

type Report = dict[str, Any]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("folder", nargs="+", type=Path)
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(table({folder.name: read(folder) for folder in options.folder}))
    return 0


def read(folder: Path) -> list[Report]:
    return [json.loads(file.read_text(encoding="utf-8")) for file in sorted(folder.glob("*.json"))]


def table(computers: Mapping[str, Sequence[Report]]) -> str:
    """One column for each computer, one line for each test. A result that is missing never looks like a pass."""
    lines = [["Scenario", "Test", *computers], ["---"] * (2 + len(computers))]
    for what in ("system", "processor", "memory", "gpu", "commit"):
        lines.append(["", what, *(_facts(reports, what) for reports in computers.values())])
    results: dict[tuple[str, str], dict[str, str]] = {}
    for name, reports in computers.items():
        for report in reports:
            for test in report["tests"]:
                line = results.setdefault((report["scenario"], test["test"]), {})
                line[name] = _outcome(test)
    for (scenario, test), line in sorted(results.items(), key=lambda it: it[0][0]):
        cells = [line.get(name, "**no result**") for name in computers]
        lines.append([scenario.removeprefix("scenario_").lstrip("0"), test, *cells])
    return "\n".join(f"| {' | '.join(_cell(cell) for cell in line)} |" for line in lines)


def _facts(reports: Iterable[Report], what: str) -> str:
    found = {report["commit"] if what == "commit" else report["system"][what] for report in reports}
    return ", ".join(sorted(found)) or "**no result**"


def _outcome(test: dict[str, Any]) -> str:
    outcome = test["outcome"]
    shown = outcome if outcome == "passed" else f"**{outcome}**"
    remarks = [test.get("reason"), *test.get("notes", [])]
    return ". ".join([shown, *(remark for remark in remarks if remark)])


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


if __name__ == "__main__":
    sys.exit(main())
