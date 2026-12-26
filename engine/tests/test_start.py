"""The engine as a program: how it talks with the app that starts it."""

import json
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import httpx
import pytest
from packaging.requirements import Requirement

WITHOUT = """
import json, pathlib, runpy, sys
from importlib.machinery import PathFinder

left_out = set(json.loads(pathlib.Path(sys.argv.pop(1)).read_text("utf-8")))


class Finder(PathFinder):
    @classmethod
    def find_spec(cls, name, path=None, target=None):
        found = super().find_spec(name, path, target)
        if found and found.origin in left_out:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return found


sys.meta_path.insert(0, Finder)
runpy.run_module("nx_engine", run_name="__main__", alter_sys=True)
"""
"""Runs the engine as if some files were not on this computer."""


def test_the_app_starts_the_engine_asks_for_a_workspace_and_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NX_ALLOW_FAKES", "1")
    folder = tmp_path / "Nx Tést data"
    command = [sys.executable, "-I", "-m", "nx_engine", "--data-dir", str(folder)]
    pipe = subprocess.PIPE
    with subprocess.Popen(command, stdin=pipe, stdout=pipe, text=True) as engine:
        assert engine.stdin and engine.stdout
        # A field that a later app may send is ignored.
        first = {"protocol": 1, "token": "secret", "first_workspace": "ask", "new": [1]}
        engine.stdin.write(json.dumps(first) + "\n")
        engine.stdin.flush()
        ready = json.loads(engine.stdout.readline())
        assert (ready["event"], ready["protocol"]) == ("ready", 1)
        url = f"http://127.0.0.1:{ready['port']}/api/v1/core/status"
        assert httpx.get(url, trust_env=False).status_code == 401
        signed_in = {"Authorization": "Bearer secret"}
        status = httpx.get(url, headers=signed_in, trust_env=False).json()
        assert status["workspace_problem"]["code"] == "core.no_workspace"
        engine.stdin.write('{"command": "shutdown"}\n')
        engine.stdin.flush()
        assert engine.wait(20) == 0


def test_a_wrong_first_line_is_refused_without_showing_it() -> None:
    command = [sys.executable, "-I", "-m", "nx_engine"]
    line = '{"token": "secret"}\n'
    ended = subprocess.run(command, input=line, capture_output=True, text=True, timeout=30)
    assert ended.returncode != 0
    assert "first line of standard input" in ended.stderr
    assert "secret" not in ended.stderr + ended.stdout


def test_the_engine_starts_without_the_packages_of_a_team_server(tmp_path: Path) -> None:
    """The installers of the desktop app leave these packages out, and the checks have them."""
    desktop = _needs("nx-engine")
    server_only = _needs("nx-engine", "server") - desktop
    assert {"prometheus-client", "pg8000", "signxml"} <= server_only
    files = [
        str(file.locate())
        for name in server_only
        for file in metadata.files(name) or ()
        if file.suffix != ".pyc"
    ]
    left_out = tmp_path / "left-out.json"
    left_out.write_text(json.dumps(files), encoding="utf-8")
    data = str(tmp_path / "data")
    command = [sys.executable, "-I", "-c", WITHOUT, str(left_out), "--data-dir", data]
    pipe = subprocess.PIPE
    with subprocess.Popen(command, stdin=pipe, stdout=pipe, text=True) as engine:
        assert engine.stdin and engine.stdout
        engine.stdin.write('{"protocol": 1, "token": "secret"}\n')
        engine.stdin.flush()
        ready = json.loads(engine.stdout.readline() or '{"event": "ended"}')
        assert ready["event"] == "ready"
        url = f"http://127.0.0.1:{ready['port']}/api/v1/core/status"
        status = httpx.get(url, headers={"Authorization": "Bearer secret"}, trust_env=False)
        assert status.json()["workspace_problem"] is None
        engine.stdin.write('{"command": "shutdown"}\n')
        engine.stdin.flush()
        assert engine.wait(20) == 0


def _needs(name: str, *extras: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """Return the names of all packages that this package brings along here."""
    found: set[str] = set()
    for text in metadata.requires(name) or ():
        needed = Requirement(text)
        package = re.sub(r"[-_.]+", "-", needed.name).lower()
        marker = needed.marker
        if marker and not any(marker.evaluate({"extra": extra}) for extra in ("", *extras)):
            continue
        if package in seen | found:
            continue
        found.add(package)
        found |= _needs(package, *needed.extras, seen=seen | found)
    return found
