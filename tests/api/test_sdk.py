"""The guides `sdk.md`, `command-line.md` and `webhooks.md`, run as they are printed, against a real engine.

The models, the graphics card and the program that trains are stand-ins, see `live.py`. What a person
does on a screen, such as the fit check, is done here through the address that the screens use.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

import pytest
from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeEgress
from nx_engine.modules.projects.messages.content import Content, Line
from nx_engine.modules.projects.messages.senders import ChannelKind, Hook, SendError, send

from .conftest import ROOT
from .live import Engine, door_for_scripts, running
from .test_examples import call, overrule_the_fit_check

GUIDES = ROOT / "docs/api"
SDK = ROOT / "sdk"


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Engine]:
    with running(tmp_path_factory.mktemp("engine")) as found:
        yield found


@pytest.fixture(scope="module")
def door(engine: Engine) -> Engine:
    return door_for_scripts(engine)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return Path(shutil.copytree(GUIDES / "examples", tmp_path / "examples"))


@pytest.fixture
def env(door: Engine) -> dict[str, str]:
    return {
        **os.environ,
        "NX_API_URL": door.url,
        "NX_API_KEY": door.token,
        "PYTHONPATH": str(SDK),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONWARNINGS": "error",
    }


class Script:
    """A script that runs. Its output can be read while it runs, and answered."""

    def __init__(self, command: list[str], folder: Path, env: dict[str, str]) -> None:
        self._process = subprocess.Popen(
            [sys.executable, *command],
            cwd=folder,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )
        self.said = ""
        self._lines: Queue[str] = Queue()
        Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._process.stdout
        while sign := self._process.stdout.read(1):
            self._lines.put(sign)

    def until(self, pattern: str, seconds: float = 60) -> re.Match[str]:
        until = time.monotonic() + seconds
        while not (found := re.search(pattern, self.said)):
            is_over = self._process.poll() is not None
            try:
                self.said += self._lines.get(timeout=0.2)
            except Empty:
                if is_over or time.monotonic() > until:
                    raise AssertionError(f"It never said {pattern}:\n{self.said}") from None
        return found

    def type(self, text: str) -> None:
        assert self._process.stdin
        self._process.stdin.write(text)
        self._process.stdin.flush()

    def ended(self) -> int:
        code = self._process.wait(60)
        while not self._lines.empty():
            self.said += self._lines.get()
        return code

    def stop(self) -> None:
        self._process.kill()
        self._process.wait(10)


def blocks(guide: str, language: str = "") -> list[str]:
    """The blocks of code in one language, in the order of the guide."""
    parts = re.split(r"^```(\w*)\n", (GUIDES / guide).read_text("utf-8"), flags=re.M)
    # Text, language, code, "", text, language, code, "" and so on.
    return [code for named, code in zip(parts[1::4], parts[2::4], strict=True) if named == language]


def test_from_a_file_to_a_tested_model_in_fewer_than_40_lines(
    engine: Engine, folder: Path, env: dict[str, str]
) -> None:
    file = folder / "sdk" / "file_to_tested_model.py"
    count = len(file.read_text("utf-8").splitlines())
    assert count < 40
    assert f"in {count} lines" in (GUIDES / "sdk.md").read_text("utf-8")
    [command] = [text for text in blocks("sdk.md") if text.startswith("python")]

    script = Script(shlex.split(command)[1:], folder / "sdk", env)
    line_id = script.until(r"LINE_ID (\S+)\n")[1]
    script.until("press Enter")
    overrule_the_fit_check(engine, line_id)
    script.type("\n")
    script.until("Waiting for a person to decide: .+\n")
    project_id = call(engine, "GET", f"/projects/lines/{line_id}")["project_id"]
    query = {"project_id": project_id, "state": "open"}
    [gate] = call(engine, "GET", "/registry/gates", params=query)["items"]
    seen = call(engine, "GET", f"/registry/gates/{gate['id']}")["seen"]
    yes = {"seen": seen, "approve": True, "reason": "Made-up data for a test"}
    call(engine, "POST", f"/registry/gates/{gate['id']}/decision", json=yes)

    assert script.ended() == 0, script.said
    assert "Rows: 2" in script.said
    assert re.search(r"^passed - ", script.said, re.M), script.said
    version_id = script.until(r"VERSION_ID (\S+)")[1]
    result = call(engine, "GET", f"/evaluation/versions/{version_id}/gate")["gate"]
    assert result["status"] == "passed"
    assert result["safety_run_id"]

    # Half of the cases of a test set are blind, so the same dataset never gets a second set.
    sets = call(engine, "GET", "/evaluation/test-sets", params={"line_id": line_id})["items"]
    [ours] = [one["test_set"] for one in sets if one["test_set"]["blind_cases"]]
    [dataset] = call(engine, "GET", "/datasets/versions", params={"line_id": line_id})["items"]
    again = f"Client().tests.set_from_dataset({dataset['id']!r})['id']"
    script = Script(["-c", f"from nx_finetuning import Client; print({again})"], folder, env)
    assert script.ended() == 0, script.said
    assert ours["id"] in script.said
    after = call(engine, "GET", "/evaluation/test-sets", params={"line_id": line_id})["items"]
    assert len(after) == len(sets)


def test_the_other_code_of_the_guide(folder: Path, env: dict[str, str]) -> None:
    parts = blocks("sdk.md", "python")
    assert len(parts) == 4
    (folder / "all.py").write_text("\n".join(parts), "utf-8")
    script = Script(["all.py"], folder, env)
    assert script.ended() == 0, script.said
    assert "Letters Sort a letter" in script.said
    assert "SAMPLE Letters" in script.said
    assert "projects.project_not_found There is no project" in script.said


def test_the_commands_of_the_guide_work_as_printed(
    engine: Engine, folder: Path, env: dict[str, str]
) -> None:
    lines = [line for block in blocks("command-line.md") for line in block.splitlines()]
    known: dict[str, str] = {}
    tried = set()
    for line in lines:
        command, _, note = line.partition("    # exit code ")
        words = [known.get(word, word) for word in shlex.split(command)][1:]
        assert not any(word.endswith("_ID") for word in words), f"{command}: nobody printed this"
        tried.add(words[0])
        if words == ["login"]:
            continue  # it needs the secret store, see `sdk/tests/test_cli.py`
        done = subprocess.run(
            [sys.executable, "-m", "nx_finetuning", *words],
            cwd=folder,
            env=env,
            input="y\n",
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        said = f"{command}\n{done.stdout}{done.stderr}"
        assert done.returncode == int(note or 0), said
        assert "Traceback" not in done.stderr, said
        known |= printed_ids(done.stdout)
        if words[:2] == ["lines", "create"]:
            overrule_the_fit_check(engine, known["LINE_ID"])
    assert tried == {
        *("login", "status", "projects", "lines", "documents", "datasets", "models"),
        *("train", "test", "check", "versions", "decisions", "call"),
    }
    gate = call(engine, "GET", f"/registry/gates/{known['GATE_ID']}")
    assert (gate["kind"], gate["state"]) == ("promotion", "approved"), gate
    with zipfile.ZipFile(folder / "claims-model.zip") as saved:
        assert any(name.endswith(".safetensors") for name in saved.namelist())


def printed_ids(text: str) -> dict[str, str]:
    """`LINE_ID  …` of one thing, or the first row under the heading of a list."""
    lines = [line.split() for line in text.splitlines()]
    if len(lines) > 1 and lines[0][0].endswith("_ID") and lines[0][1].isupper():
        return {lines[0][0]: lines[1][0]}
    return {
        words[0]: words[1]
        for words in lines
        if len(words) > 1 and re.fullmatch(r"[A-Z]+_ID", words[0])
    }


# --- webhooks -----------------------------------------------------------------------------------------

KEY = "whsec_U0FNUExFIGtleSB3aXRoIDMyIGJ5dGVzLCBubyBtb3Jl"
CONTENT = Content(
    subject="SAMPLE 1 decision",
    lines=(
        Line(
            about="approval",
            title="A dataset waits for a decision",
            reason="SAMPLE reason",
            count=1,
            place="Claims, Travel claims",
            path="/registry/gates/1",
            at=datetime(2026, 12, 1, 9, tzinfo=UTC),
        ),
    ),
    left_out=0,
    footer="",
    time_zone="UTC",
)


@contextmanager
def receiver(folder: Path, env: dict[str, str]) -> Iterator[tuple[Script, Callable[..., None]]]:
    """The receiver of the guide, and the sender of the app with the address of it."""
    [command] = blocks("webhooks.md")  # the only one that has no language
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    words = [port if word == "8080" else word for word in shlex.split(command)[1:]]
    script = Script(words, folder / "sdk", env | {"NX_WEBHOOK_KEY": KEY})
    address = f"http://127.0.0.1:{port}/"
    egress = FakeEgress()
    egress.allow("127.0.0.1", int(port), EgressPurpose.NOTIFICATION, internal=True)

    def deliver(message_id: str, *, key: str = KEY, at: datetime | None = None) -> None:
        hook = Hook(kind=ChannelKind.WEBHOOK, url=address, key=key)
        now = at or datetime.now(UTC)
        send(hook, egress, CONTENT, to="", message_id=message_id, now=now, server=None)

    try:
        script.until("Waiting for messages")
        yield script, deliver
    finally:
        script.stop()


def test_a_receiver_takes_what_the_app_sends_and_nothing_else(
    folder: Path, env: dict[str, str]
) -> None:
    other = "whsec_U0FNUExFIGFub3RoZXIga2V5IHRoYXQgaXMgbG9uZw=="
    with receiver(folder, env) as (script, deliver):
        deliver("m1")
        script.until("SAMPLE 1 decision\n  Claims, Travel claims: A dataset waits .+\n")
        deliver("m1")  # the app did not hear the answer, and sends it again
        with pytest.raises(SendError):
            deliver("m2", key=other)
        script.until(r"Refused: The signature is wrong\.")
        with pytest.raises(SendError):
            deliver("m3", at=datetime.now(UTC) - timedelta(minutes=6))
        script.until(r"Refused: The message is 36\d seconds old\.")
        assert script.said.count("SAMPLE 1 decision") == 1, "the same message came twice"


def test_the_guide_shows_what_the_app_sends() -> None:
    import json

    from nx_engine.modules.projects.messages.content import as_data

    [shown] = map(json.loads, blocks("webhooks.md", "json"))
    sent = as_data(CONTENT, "https://nx.example", at=datetime(2026, 12, 1, 9, tzinfo=UTC))
    assert shown.keys() == sent.keys()
    assert shown["type"] == sent["type"]
    assert shown["data"].keys() == sent["data"].keys()
    assert shown["data"]["items"][0].keys() == sent["data"]["items"][0].keys()
