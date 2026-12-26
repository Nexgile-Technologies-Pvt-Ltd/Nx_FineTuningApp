"""How `nx check` splits its work."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from nx_tasks import check, ci, cli
from nx_tasks.changed import everything
from nx_tasks.check import _python_types
from nx_tasks.shell import ROOT, python_module, run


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


@pytest.mark.parametrize(("failures", "again"), [(1, 1), (20, 1), (21, 0)])
def test_only_a_few_failures_run_a_second_time_and_all_are_named_first(
    failures: int,
    again: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Otherwise GitHub would open an issue for these made-up tests.
    monkeypatch.setattr(ci, "UNSTABLE", tmp_path / "unstable.json")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    runs: list[str] = []

    def second() -> str:
        runs.append(capsys.readouterr().out)
        return ""

    output = "\n".join(f"FAILED tests/test_a.py::test_{n} - no" for n in range(failures))
    step = check.Step("Python tests", lambda: output, second)
    assert check._run_steps([step], on_github=True) == (0 if again else 1)
    assert len(runs) == again
    said = runs[0] if again else capsys.readouterr().out
    assert all(f"tests/test_a.py::test_{n}\n" in said for n in range(failures))


def test_on_github_the_tests_end_before_the_computer_is_stopped() -> None:
    workflows = [ROOT / ".github/workflows" / name for name in ("checks.yml", "systems.yml")]
    limits = [
        int(line.partition(":")[2])
        for workflow in workflows
        for line in workflow.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("timeout-minutes:")
    ]
    assert limits
    assert (min(limits) - 10) * 60 >= check.TESTS_END_AFTER
