"""What `nx check --ci` does on top on GitHub."""

import json
import subprocess
from pathlib import Path

import pytest
from nx_tasks import check, ci
from nx_tasks.check import Step

PYTEST = """
FAILED engine/nx_engine/modules/cost/tests/test_cost.py::test_sum[a b] - assert 1 == 2
ERROR engine/tests/test_api.py::test_x - RuntimeError
1 failed, 1 error
"""
VITEST = " FAIL  src/renderer/features/hello/Hello.test.tsx > Hello > shows a list\n"


def test_the_names_of_failed_tests_are_found() -> None:
    assert ci.failed_tests(PYTEST) == [
        "engine/nx_engine/modules/cost/tests/test_cost.py::test_sum[a b]",
        "engine/tests/test_api.py::test_x",
    ]
    assert ci.failed_tests(VITEST) == [
        "src/renderer/features/hello/Hello.test.tsx > Hello > shows a list"
    ]


def test_the_owner_of_a_test_comes_from_its_module() -> None:
    assert ci.owner_of("engine/nx_engine/modules/cost/tests/test_cost.py::test_x") == "dev6"
    assert ci.owner_of("src/renderer/features/hello/Hello.test.tsx") == "dev209"
    assert ci.owner_of("gateway/tests/test_pass.py::test_x") == "dev149"
    assert ci.owner_of("tests/api/test_tuning.py::test_x") == "dev18"
    assert ci.owner_of("workers/trainer/tests/test_scripts.py::test_x") == "dev111"


def test_a_test_that_passes_the_second_time_is_unstable_and_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ci, "UNSTABLE", tmp_path / "unstable.json")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    step = Step("Python tests", lambda: PYTEST, lambda: "")
    assert check._run_steps([step], on_github=True) == 0
    assert set(json.loads((tmp_path / "unstable.json").read_text())) == set(ci.failed_tests(PYTEST))
    assert "::warning" in capsys.readouterr().out


def test_a_test_that_fails_twice_is_shown_beside_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ci, "UNSTABLE", tmp_path / "unstable.json")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    step = Step("Python tests", lambda: PYTEST, lambda: PYTEST)
    assert check._run_steps([step], on_github=True) == 1
    assert "::error title=Python tests::" in capsys.readouterr().out
    assert "test_cost.py::test_sum" in (tmp_path / "summary.md").read_text()
    assert not (tmp_path / "unstable.json").exists()


def test_an_unstable_test_gets_one_issue_with_its_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci, "UNSTABLE", tmp_path / "unstable.json")
    ci.remember_unstable(PYTEST)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/name")
    known = [{"title": "Unstable test: engine/tests/test_api.py::test_x", "number": 7}]
    calls: list[list[str]] = []

    def run(command: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(known))

    monkeypatch.setattr(ci, "run", run)
    assert ci.report_unstable() == 0
    assert len(calls) == 3
    comment = next(call for call in calls if "/issues/7/comments" in call[2])
    issue = next(call for call in calls[1:] if call is not comment)
    assert any("test_x" not in part for part in comment)
    assert "labels[]=dev6" in issue
    assert "labels[]=unstable-test" in issue
