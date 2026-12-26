"""How `nx check` splits its work."""

from __future__ import annotations

import re
from collections.abc import Sequence

import pytest
from nx_tasks import check, cli
from nx_tasks.changed import everything
from nx_tasks.check import _python_types
from nx_tasks.shell import python_module, run


def test_the_types_of_each_worker_are_checked_by_themselves() -> None:
    # `engine/tests` and `workers/trainer/tests` are both the package `tests`, which mypy refuses in one run.
    steps = _python_types(["engine", "conftest.py", "tools", "workers/mlx", "workers/trainer"])
    assert [step.name for step in steps] == [
        "Python types",
        "Python types of workers/mlx",
        "Python types of workers/trainer",
    ]
    assert [step.name for step in _python_types(["workers/mlx"])] == ["Python types of workers/mlx"]


def test_the_parts_share_all_test_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)

    def files(*options: str) -> set[str]:
        command = python_module(
            "pytest", "--collect-only", "-q", "-n", "0", *options, "tools", "sdk"
        )
        return set(re.findall(r"^(\S+\.py)::", run(command).stdout, re.MULTILINE))

    parts = [files("--part", f"{number}/3") for number in (1, 2, 3)]
    assert len(files()) == sum(len(part) for part in parts) > 5
    assert set.union(*parts) == files()


def test_part_0_does_everything_but_the_python_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[list[str]] = []
    monkeypatch.setattr(check, "_scope", lambda *_: everything())
    monkeypatch.setattr(check, "ensure_installed", lambda: None)

    def note(steps: Sequence[check.Step], **_: object) -> int:
        done.append([step.name for step in steps])
        return 0

    monkeypatch.setattr(check, "_run_steps", note)
    for part in (None, "0/4", "1/4", "2/4"):
        check.check(everything=True, base=None, fix=False, part=part)
    whole, rest, first, second = done
    assert {"Python tests", "Python lint", "TypeScript tests", "documents"} <= set(whole)
    assert rest == [step for step in whole if step != "Python tests"]
    assert first == second == ["Python tests"]


@pytest.mark.parametrize("wrong", ["2", "0/0", "5/4", "a/b", ""])
def test_a_part_is_written_like_two_of_four(wrong: str) -> None:
    with pytest.raises(SystemExit):
        cli.main(["check", "--part", wrong])
