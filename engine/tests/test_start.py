"""The engine as a program: how it talks with the app that starts it."""

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest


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
