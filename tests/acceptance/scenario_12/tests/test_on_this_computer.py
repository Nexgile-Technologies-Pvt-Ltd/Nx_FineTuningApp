"""The result of scenario 12 says what went wrong."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

from tests.acceptance.scenario_12 import another_user, on_this_computer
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


@pytest.fixture(autouse=True)
def closed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test closes the real app of this computer."""
    calls: list[str] = []
    monkeypatch.setattr(on_this_computer, "close_the_app", lambda: calls.append("closed"))
    return calls


def test_only_a_failed_step_closes_the_app_that_it_may_have_left_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closed: list[str]
) -> None:
    monkeypatch.setattr(on_this_computer, "RESULTS", tmp_path)
    on_this_computer.try_step("Passed", list)
    assert closed == []

    def step() -> list[str]:
        raise subprocess.CalledProcessError(1, "update_windows.py", "Error: no")

    on_this_computer.try_step("Failed", step)
    assert closed == ["closed"]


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


@pytest.mark.skipif(sys.platform == "win32", reason="it would add a user to this computer")
def test_only_windows_tries_it_as_a_new_user() -> None:
    entries = [on_this_computer.try_step(*step) for step in on_this_computer.another_user_steps()]
    assert [entry.outcome for entry in entries] == ["not run", "not run"]
    assert all("Zoë Müller 李" in entry.test for entry in entries)


def test_a_program_of_another_user_fails_with_what_it_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, codes = another_user.User("made-up", tmp_path), [0, 1]

    def run_as(name: str, password: str, command: str, folder: Path) -> int:
        assert (name, password, folder) == (another_user.NAME, "made-up", tmp_path)
        assert command.endswith(f'"{tmp_path / "start.cmd"}"')
        (tmp_path / "said.txt").write_text("the folder of Zoë Müller 李\n", encoding="utf-8")
        return codes.pop(0)

    monkeypatch.setattr(another_user, "_run_as", run_as)
    assert user.run("python", "a script.py", "--built") == "the folder of Zoë Müller 李\n"
    lines = (tmp_path / "start.cmd").read_text(encoding="utf-8").splitlines()
    assert lines[1].startswith("chcp 65001")
    assert lines[-1].startswith('python "a script.py" --built > ')
    with pytest.raises(subprocess.CalledProcessError) as caught:
        user.run("python", "a script.py")
    assert caught.value.output == "the folder of Zoë Müller 李\n"
