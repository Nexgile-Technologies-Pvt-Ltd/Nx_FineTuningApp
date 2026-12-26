"""`nx setup`: what it says when the computer is not ready, and that it can be run again."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from nx_tasks import setup
from nx_tasks.shell import OutsideError, TaskError


def answer(code: int, text: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, text)


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty repository in a folder with spaces, accents and a long name."""
    root = tmp_path / "Größe und Maß" / ("a long name " * 12).strip() / "Nx FineTuningApp"
    root.mkdir(parents=True)
    for name in ("uv.lock", "pnpm-lock.yaml", "package.json", "pyproject.toml"):
        (root / name).write_text(name)
    monkeypatch.setattr(setup, "ROOT", root)
    monkeypatch.setattr(setup, "STATE", root / ".nx")
    monkeypatch.setattr(setup, "STAMP", root / ".nx" / "installed.json")
    monkeypatch.setattr(setup, "find", lambda program: f"/bin/{program}")
    return root


def test_an_old_python_is_named_with_the_command_that_fixes_it() -> None:
    with pytest.raises(
        TaskError, match=r"Python 3\.12 is needed, and this is Python 3\.11\.9.*uv python install"
    ):
        setup.check_python((3, 11, 9))
    setup.check_python((3, 12, 0))


@pytest.mark.parametrize(
    ("version", "found"), [(None, "it was not found"), ((20, 19, 0), "this computer has 20.19.0")]
)
def test_a_missing_or_old_node_is_named_with_the_place_to_get_it(
    version: tuple[int, ...] | None, found: str
) -> None:
    with pytest.raises(TaskError) as error:
        setup.check_node(version)
    assert found in str(error.value)
    assert "https://nodejs.org" in str(error.value)


def test_long_paths_are_explained_only_on_a_windows_that_limits_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(setup, "WINDOWS", True)
    monkeypatch.setattr(setup, "long_paths_enabled", lambda: False)
    assert "LongPathsEnabled" in (setup.long_path_warning() or "")
    monkeypatch.setattr(setup, "long_paths_enabled", lambda: True)
    assert setup.long_path_warning() is None


@pytest.mark.skipif(
    sys.platform != "win32" or "CI" not in os.environ,
    reason="changes a setting of Windows, so it runs on a computer of GitHub only",
)
def test_the_real_setting_of_windows_is_read() -> None:
    winreg = importlib.import_module("winreg")
    place, name = r"SYSTEM\CurrentControlSet\Control\FileSystem", "LongPathsEnabled"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, place, 0, winreg.KEY_ALL_ACCESS) as key:
        before, kind = winreg.QueryValueEx(key, name)
        try:
            winreg.SetValueEx(key, name, 0, kind, 0)
            limited = setup.long_path_warning()
            winreg.SetValueEx(key, name, 0, kind, 1)
            free = setup.long_path_warning()
        finally:
            winreg.SetValueEx(key, name, 0, kind, before)
    assert "260 characters" in (limited or "") and free is None


@pytest.mark.parametrize(
    "output",
    [
        "error: Request failed after 3 retries\n  Caused by: dns error: failed to lookup address information",
        "ERR_PNPM_META_FETCH_FAIL  GET https://registry.npmjs.org/react: getaddrinfo ENOTFOUND",
        "error: Network connectivity is disabled, but the package is not cached",
    ],
)
def test_without_a_network_one_message_says_so(
    repository: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    monkeypatch.setattr(setup, "run", lambda *_args, **_options: answer(2, output))
    with pytest.raises(OutsideError) as error:
        setup.install()
    assert "cannot reach the package server" in str(error.value)
    assert "Caused by" not in str(error.value)


def test_another_failure_shows_the_last_lines_and_the_log(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "\n".join(f"line {number}" for number in range(100))
    monkeypatch.setattr(setup, "run", lambda *_args, **_options: answer(1, text))
    with pytest.raises(TaskError) as error:
        setup.install()
    assert not isinstance(error.value, OutsideError)
    assert "line 99" in str(error.value)
    assert "line 10\n" not in str(error.value)
    assert "install-python.log" in str(error.value)


def test_an_interrupted_setup_is_finished_by_the_next_command(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    broken = True

    def run(command: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        calls.append(Path(command[0]).name)
        if broken and calls[-1] == "pnpm":
            raise KeyboardInterrupt
        return answer(0, "v24.1.0")

    monkeypatch.setattr(setup, "run", run)
    monkeypatch.setattr(setup, "pnpm", lambda: ["/bin/pnpm"])
    with pytest.raises(KeyboardInterrupt):
        setup.install()
    assert not setup.STAMP.exists()
    broken = False
    setup.ensure_installed()
    assert calls.count("pnpm") == 2
    assert json.loads(setup.STAMP.read_text()) == setup.lockfile_digests()
    calls.clear()
    setup.ensure_installed()
    assert calls == []


def test_a_changed_lockfile_is_installed_again(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return answer(0, "v24.1.0")

    monkeypatch.setattr(setup, "run", run)
    setup.install(ci=True)
    assert "--locked" in calls[0]
    assert "--frozen-lockfile" in calls[1]
    calls.clear()
    (repository / "uv.lock").write_text("newer")
    setup.ensure_installed()
    assert ["sync" in " ".join(command) for command in calls].count(True) == 1


def test_on_github_a_failed_download_is_tried_once_more(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [answer(1, "dns error"), answer(0), answer(0)]
    waited: list[float] = []
    monkeypatch.setattr(setup, "run", lambda *_args, **_options: answers.pop(0))
    monkeypatch.setattr("time.sleep", waited.append)
    setup.install(ci=True)
    assert waited == [30]
    assert answers == []
