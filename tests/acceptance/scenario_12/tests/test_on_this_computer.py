"""The result of scenario 12 says what went wrong."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acceptance.scenario_12 import on_this_computer
from tests.acceptance.scenario_12.on_this_computer import last_line


@pytest.mark.parametrize(
    ("output", "line"),
    [
        ("Traceback\nValueError: no such file: a\n", "ValueError: no such file: a"),
        (
            "AssertionError [ERR_ASSERTION]: the engine stopped\n{\n  code: 'x'\n}\n\nNode.js v22.24.0\n",
            "AssertionError [ERR_ASSERTION]: the engine stopped",
        ),
        (
            "Error: the project is not there\nError Context: a/b.md\n",
            "Error: the project is not there",
        ),
        ("one\ntwo\n\n", "two"),
        ("", "it ended without a message"),
    ],
)
def test_the_reason_is_the_line_that_names_the_error(output: str, line: str) -> None:
    assert last_line(output) == line


def test_a_failed_step_keeps_everything_that_it_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(on_this_computer, "RESULTS", tmp_path)
    said = "::error::`python.exe` ended with 1: Traceback%0AModuleNotFoundError: No module named 'a'%0A"

    def step() -> list[str]:
        raise subprocess.CalledProcessError(1, "check_here.py", said)

    entry = on_this_computer.try_step("First start: Zoë", step)
    assert (entry.outcome, entry.reason) == ("failed", "ModuleNotFoundError: No module named 'a'")
    [log] = tmp_path.glob("*.log")
    assert log.read_text(encoding="utf-8").splitlines()[1] == entry.reason
    assert "Traceback" in capsys.readouterr().out


def test_a_screen_that_does_not_know_a_character_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def step() -> list[str]:
        raise subprocess.CalledProcessError(1, "run.py", "✘ the user uploads files\nError: 李")

    screen = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")  # as on GitHub's Windows
    monkeypatch.setattr(sys, "stdout", screen)
    monkeypatch.setattr(sys, "argv", ["on_this_computer.py"])
    monkeypatch.setattr(on_this_computer, "RESULTS", tmp_path)
    monkeypatch.setattr(on_this_computer, "install_steps", lambda: [("Scenario 2", step)])
    assert on_this_computer.main() == 1
    assert "✘ the user" in (tmp_path / "scenario_12_scenario_2.log").read_text(encoding="utf-8")
    assert "Error: 李" in (tmp_path / "scenario_12_install.json").read_text(encoding="utf-8")
