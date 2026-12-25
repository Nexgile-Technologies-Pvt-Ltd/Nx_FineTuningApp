"""The commands of `docs/api/README.md`, run as they are printed, against a real engine.

The models, the graphics card and the program that trains are stand-ins, see `live.py`.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread
from typing import Any

import httpx
import pytest

from .conftest import ROOT
from .live import Engine, door_for_scripts, running

GUIDE = ROOT / "docs/api/README.md"
EXAMPLES = GUIDE.parent / "examples"


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Engine]:
    with running(tmp_path_factory.mktemp("engine")) as found:
        yield found


@pytest.fixture(scope="module")
def door(engine: Engine) -> Engine:
    """The address for scripts, with a key that a person has made."""
    return door_for_scripts(engine)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The examples, copied as the guide says."""
    return Path(shutil.copytree(EXAMPLES, tmp_path / "my examples"))


@contextmanager
def line_that_breaks(door: Engine, after: int) -> Iterator[str]:
    """An address that passes everything on to the app, and once drops a connection when
    `after` bytes have gone through it."""
    port = int(door.url.rpartition(":")[2])
    left = [after]

    def pass_on(source: socket.socket, target: socket.socket, counts: bool) -> None:
        with suppress(OSError):
            while piece := source.recv(65536):
                # The app answers only to its own address.
                piece = piece.replace(b"Host: 127.0.0.1:%d" % here, b"Host: 127.0.0.1:%d" % port)
                if counts and left[0] > 0:
                    left[0] -= len(piece)
                    if left[0] <= 0:
                        break
                target.sendall(piece)
        for end in (source, target):
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
            end.close()  # else the script may wait for ever to get rid of the rest of its file

    def answer_calls() -> None:
        with suppress(OSError):
            while True:
                near, _ = listener.accept()
                far = socket.create_connection(("127.0.0.1", port))
                for source, target, counts in ((near, far, True), (far, near, False)):
                    Thread(target=pass_on, args=(source, target, counts), daemon=True).start()

    with socket.create_server(("127.0.0.1", 0)) as listener:
        here = listener.getsockname()[1]
        Thread(target=answer_calls, daemon=True).start()
        yield f"http://127.0.0.1:{here}"


def start(
    door: Engine, folder: Path, command: list[str], typed: str = ""
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "NX_API_URL": door.url, "NX_API_KEY": door.token}
    env |= {"PYTHONIOENCODING": "utf-8", "PYTHONWARNINGS": "error"}
    return subprocess.run(
        [sys.executable, *command[1:]],
        cwd=folder,
        env=env,
        input=typed,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def call(engine: Engine, method: str, path: str, **more: Any) -> Any:
    signed_in = {"Authorization": f"Bearer {engine.token}"}
    answer = httpx.request(method, f"{engine.url}/api/v1{path}", headers=signed_in, **more)
    assert answer.status_code < 300, answer.text
    return answer.json()


def overrule_the_fit_check(engine: Engine, line_id: str) -> None:
    """What a person does on the screen before the first run."""
    names = ("narrowness", "facts", "form", "citation", "per_person", "rules")
    body = {"line_id": line_id, "answers": dict.fromkeys(names, "unknown")}
    call(engine, "POST", "/fit/verdicts", json=body)
    body = {
        "line_id": line_id,
        "approver": "Sample Owner",
        "kind": "other",
        "reason": "Made-up data for a test",
        "ends_on": str((datetime.now(UTC) + timedelta(days=7)).date()),
    }
    call(engine, "POST", "/fit/overrides", json=body)


def printed_commands() -> list[tuple[str, str]]:
    """Each command of the guide, and what stands behind it as a comment."""
    blocks = re.findall(r"^```\n(python .*?)^```$", GUIDE.read_text("utf-8"), re.M | re.S)
    lines = [line for block in blocks for line in block.splitlines()]
    return [(line.split("  #")[0], line.partition("  #")[2].strip()) for line in lines]


def test_the_commands_of_the_guide_work_as_printed(
    engine: Engine, door: Engine, folder: Path
) -> None:
    commands = printed_commands()
    assert {shlex.split(command)[1] for command, _ in commands} == {
        path.name
        for path in EXAMPLES.glob("*.py")
        # The last one is in the guide `openai.md`, and `test_tuning.py` runs it.
        if path.name not in ("nx_api.py", "openai_tuning.py")
    }, "every example stands in the guide"
    known: dict[str, str] = {}
    for command, note in commands:
        words = [known.get(word, word) for word in shlex.split(command)]
        assert not any(word.endswith("_ID") for word in words), f"{command}: nobody printed this"
        done = start(door, folder, words, typed="y\n" * 5)
        said = f"{command}\n{done.stdout}{done.stderr}"
        assert (done.returncode != 0) is note.startswith("stops"), said
        assert "Traceback" not in done.stderr, said
        # When a script prints more than one of a kind, the first one is the one to go on with.
        known |= dict(reversed(re.findall(r"^([A-Z_]+_ID) (\S+)", done.stdout, re.M)))
        if words[1] == "project.py":
            overrule_the_fit_check(engine, known["LINE_ID"])

    gate = call(engine, "GET", f"/registry/gates/{known['GATE_ID']}")
    assert (gate["kind"], gate["state"]) == ("promotion", "approved"), gate
    assert gate["problems"] == []
    with zipfile.ZipFile(folder / "claims-model.zip") as saved:
        assert any(name.endswith(".safetensors") for name in saved.namelist())
    found = call(engine, "GET", "/sources/documents", params={"project_id": known["PROJECT_ID"]})
    assert {row["path"] for row in found["items"]} == {"travel.txt", "rules/meals.txt"}


def test_a_large_upload_that_breaks_off_goes_on_where_it_stopped(
    engine: Engine, door: Engine, folder: Path
) -> None:
    made = {"name": "SAMPLE upload", "business_unit": "Sample unit", "owner_name": "Sample Owner"}
    project = call(engine, "POST", "/projects", json=made)["id"]
    large = folder / "sample-documents" / "z-large.txt"
    large.write_text("SAMPLE. One line of a long document.\n" * 200_000, "utf-8")
    command = ["python", "upload.py", project, "sample-documents"]

    with line_that_breaks(door, after=3_000_000) as address:
        broken = start(replace(door, url=address), folder, command)
        assert broken.returncode == 1, broken.stdout + broken.stderr
        assert "failed" in broken.stderr and "Traceback" not in broken.stderr
        again = start(replace(door, url=address), folder, command)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "Going on after 2 files." in again.stdout

    found = call(engine, "GET", "/sources/documents", params={"project_id": project})["items"]
    sizes = {row["path"]: row["size_bytes"] for row in found}
    assert sorted(sizes) == ["rules/meals.txt", "travel.txt", "z-large.txt"]
    assert sizes["z-large.txt"] == large.stat().st_size
    assert len(found) == 3, "no part of the broken file became a document"
