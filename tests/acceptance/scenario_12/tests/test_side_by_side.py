"""The table never hides that something did not run."""

import importlib.util
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("side_by_side", HERE / "side_by_side.py")
assert spec and spec.loader
side_by_side = importlib.util.module_from_spec(spec)
spec.loader.exec_module(side_by_side)


def report(system: str, *tests: dict[str, Any]) -> dict[str, Any]:
    about = {"system": system, "processor": "p", "memory": "8 GB", "gpu": "none found"}
    return {"scenario": "scenario_12", "commit": "abc1234", "system": about, "tests": [*tests]}


def test_each_computer_has_a_column_and_what_is_missing_is_named() -> None:
    install = {"test": "Install | use", "outcome": "passed", "notes": ["no rights"]}
    update = {"test": "Update", "outcome": "not run", "reason": "not built yet (#40)"}
    text = side_by_side.table(
        {
            "Linux": [report("Ubuntu 24.04", install, update)],
            "Windows": [report("Windows 11", {**install, "outcome": "failed", "reason": "code 5"})],
            "macOS": [],
        }
    )
    lines = text.splitlines()
    assert lines[0] == "| Scenario | Test | Linux | Windows | macOS |"
    assert lines[2] == "|  | system | Ubuntu 24.04 | Windows 11 | **no result** |"
    assert lines[-2] == (
        "| 12 | Install \\| use | passed. no rights | **failed**. code 5. no rights | **no result** |"
    )
    assert lines[-1] == (
        "| 12 | Update | **not run**. not built yet (#40) | **no result** | **no result** |"
    )
