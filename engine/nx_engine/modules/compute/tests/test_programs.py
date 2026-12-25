"""Programs of a pack for other modules, such as the model server."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from nx_engine.contracts.compute import InstalledPack, PackError, PackKind
from nx_engine.modules.compute.programs import Programs
from nx_engine.modules.compute.runs.processes import Worker

SERVER = PackKind.MODEL_SERVER
SHOW = "import os; print(sorted(os.environ)); print(os.environ['PATH'])"


@pytest.fixture
def programs(tmp_path: Path) -> Iterator[Programs]:
    paths = {"python": Path(sys.executable), "gone": tmp_path / "gone.exe"}
    pack = InstalledPack(kind=SERVER, version="1.0.0", root=tmp_path, programs=paths)
    yield Programs(lambda kind, version: pack, lambda: {"HF_HUB_OFFLINE": "1"})


def start(programs: Programs, folder: Path, code: str, name: str = "python") -> Worker:
    return programs.start(
        SERVER,
        name,
        ["-I", "-c", code],
        folder=folder,
        log=folder / "log.txt",
        used_by="the test",
        environment={"OWN": "1"},
    )


def wait(worker: Worker) -> None:
    until = time.monotonic() + 30
    while worker.is_running() and time.monotonic() < until:
        time.sleep(0.02)


def test_a_program_sees_no_keys_and_not_the_users_own_tools(
    programs: Programs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_TOKEN", "made-up-token")
    monkeypatch.setenv("PYTHONPATH", "/made/up")
    monkeypatch.setenv("PATH", f"/made/up/cuda/bin:{Path(sys.executable).parent}")
    worker = start(programs, tmp_path, SHOW)
    wait(worker)
    assert worker.exit_code == 0
    said = (tmp_path / "log.txt").read_text()
    assert "'HF_HUB_OFFLINE'" in said
    assert "'OWN'" in said
    assert "TOKEN" not in said
    assert "PYTHONPATH" not in said
    assert "/made/up" not in said


def test_a_pack_is_in_use_while_its_program_runs(programs: Programs, tmp_path: Path) -> None:
    worker = start(programs, tmp_path, "import time; time.sleep(60)")
    assert programs.users_of(SERVER, "1.0.0") == ["the test"]
    assert programs.users_of(SERVER, "2.0.0") == []
    found = programs.find(worker.key)
    assert found is not None
    assert found.is_running()
    assert worker.end()
    assert programs.users_of(SERVER, "1.0.0") == []
    assert programs.find(worker.key) is None


def test_a_program_that_is_not_there(programs: Programs, tmp_path: Path) -> None:
    with pytest.raises(PackError, match="cannot be started") as failed:
        start(programs, tmp_path, "", "gone")
    assert "Repair" in failed.value.next_step
    with pytest.raises(PackError, match="no program with the name"):
        start(programs, tmp_path, "", "other")
