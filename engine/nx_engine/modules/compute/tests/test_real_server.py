"""DSK-8 with nothing made up but the rows: a real SSH server, the real training software
and a tiny model that really trains. #135.

It loads about 0.4 GB and runs only when somebody asks for it:

    NX_PACK_TESTS=1 uv run pytest engine/nx_engine/modules/compute/tests/test_real_server.py

The server is this computer, so the training runs on its processor. With another Linux computer,
which is the only way on Windows (there it can be a Linux inside Windows, WSL):

    NX_SERVER=user@host:22 NX_SERVER_KEY=~/.ssh/id_ed25519 uv run pytest -k another \\
        engine/nx_engine/modules/compute/tests/test_real_server.py

On a real GPU server:

    NX_GPU_SERVER=user@host:22 NX_GPU_SERVER_KEY=~/.ssh/id_ed25519 uv run pytest -m needs_gpu \\
        engine/nx_engine/modules/compute/tests/test_real_server.py

Both make the tiny model with the Python in NX_TORCH_PYTHON, or take the one that
`test_real_pack.py` left in NX_PACK_FOLDER.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import RunState
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.training import RunFolder, TargetKind, read_record
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.runs.manager import Runs
from nx_engine.modules.compute.runs.places import LOG
from nx_engine.modules.compute.servers.place import OnServer
from nx_engine.modules.compute.servers.saved import NewServer, Servers, ServerState

from .sample_run import prepare
from .sample_server import NEEDS_SSHD, SampleServer
from .test_ssh import USER

GPU_SERVER = os.environ.get("NX_GPU_SERVER")
"""As user@host:port."""
SERVER = os.environ.get("NX_SERVER")
"""The same for a server without a GPU."""


class Real:
    def __init__(self, folder: Path, database: Database) -> None:
        self.folder, self.database = folder, database
        # The real rules for connections too.
        security = registry.get(Security)
        lists = PackLists(development_key=folder / "development.key")
        store = PackStore(
            folder / "packs",
            lambda: security.egress.client(EgressPurpose.PACK_DOWNLOAD),
            lists.keys,
        )
        self.servers = Servers(
            database.session, database.read_session, lambda: security, lists, store.downloads
        )
        self.runs = Runs(
            database.session,
            database.read_session,
            lambda target: OnServer(
                self.servers.access(target), security.egress.worker_environment
            ),
            lambda: security,
        )

    def equip(self, new: NewServer) -> str:
        server_id = self.servers.add(new).id
        shown = self.servers.check(server_id)
        assert shown.key, shown.problem
        checked = self.servers.confirm_key(server_id, shown.key.fingerprint)
        assert checked.state in (ServerState.NO_SOFTWARE, ServerState.READY), checked.problem
        self.servers.install(server_id)
        found = self.servers.join(server_id, 1500)
        assert found.state is ServerState.READY, (found.install_problem, found.problem)
        return server_id

    def train(self, server_id: str, kind: TargetKind, model: Path) -> Path:
        run_dir = self.folder / "Lauf 1"
        spec = prepare(run_dir, kind=kind, target_id=server_id if kind is TargetKind.SSH else None)
        self.runs.submit(
            run_id="run-1",
            name=spec.name,
            target_id=server_id,
            run_dir=run_dir,
            model_dir=model,
            pack=self.servers.pack(server_id),
        )
        run = self.runs.join("run-1", 900)
        log = run_dir / LOG
        said = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else ""
        assert run.state is RunState.SUCCEEDED, (run, said)
        events = self.runs.events("run-1")
        assert [e.data["type"] for e in events].count("step") == 4
        result = RunFolder(run_dir).resolve(events[-1].data["adapter"])  # type: ignore[arg-type]
        assert (result / "adapter_model.safetensors").stat().st_size > 0
        assert read_record(RunFolder(run_dir)) is not None
        # The proof that no data is left: a listing of the server.
        assert not [item for item in self.servers.contents(server_id) if item.kind == "run"]
        return run_dir


@pytest.fixture
def real(tmp_path: Path, workspace: Database) -> Iterator[Real]:
    made = Real(tmp_path, workspace)
    yield made
    made.runs.close()
    made.servers.close()


def _mini_model(python: str, target: Path) -> Path:
    script = Path(__file__).with_name("make_mini_model.py")
    subprocess.run([python, "-I", str(script), str(target)], check=True, timeout=300)
    return target


@NEEDS_SSHD
@pytest.mark.skipif(os.environ.get("NX_PACK_TESTS") != "1", reason="set NX_PACK_TESTS=1")
@pytest.mark.timeout(1800)
def test_a_tiny_model_trains_on_the_server(real: Real, tmp_path: Path) -> None:
    server = SampleServer(tmp_path / "server")
    try:
        new = NewServer(
            name="this computer over SSH",
            host="127.0.0.1",
            port=server.port,
            user=USER,
            key_path=str(server.user_key),
            folder=str(server.home),
        )
        server_id = real.equip(new)
        # `python` instead of `python3.12`: the link has to work as a copy too.
        version = real.servers.pack(server_id).version
        python = server.home / "packs" / "trainer" / version / "python" / "bin" / "python3.12"
        real.train(server_id, TargetKind.LOCAL_CPU, _mini_model(str(python), tmp_path / "Mini"))
        # Nothing of the rows is anywhere below the folder of the server.
        found = subprocess.run(
            ["grep", "-rl", "Sample form", str(server.home), "/tmp/hsperfdata", "/var/tmp"],
            capture_output=True,
            text=True,
        )
        assert found.stdout == ""
        real.servers.remove(server_id, also_there=True)
        assert [path for path in server.home.rglob("*") if path.is_file()] == []
    finally:
        server.stop()


def _another(name: str, address: str, key: str | None, **more: Any) -> NewServer:
    user, _, place = address.partition("@")
    host, _, port = place.partition(":")
    folder = f"~/.nx-test-{round(time.time())}"
    return NewServer(
        name=name, host=host, port=int(port or 22), user=user, key_path=key, folder=folder, **more
    )


def _model_for_another(folder: Path) -> Path:
    made = Path(os.environ.get("NX_PACK_FOLDER", "missing")) / "trained" / "base"
    if made.is_dir():
        return made
    return _mini_model(os.environ.get("NX_TORCH_PYTHON", sys.executable), folder / "Mini")


@pytest.mark.skipif(SERVER is None, reason="set NX_SERVER=user@host:port")
@pytest.mark.timeout(3600)
def test_a_tiny_model_trains_on_another_computer(real: Real, tmp_path: Path) -> None:
    assert SERVER
    server_id = real.equip(_another("Linux", SERVER, os.environ.get("NX_SERVER_KEY")))
    real.train(server_id, TargetKind.LOCAL_CPU, _model_for_another(tmp_path))
    real.servers.remove(server_id, also_there=True)


@pytest.mark.skipif(SERVER is None, reason="set NX_SERVER=user@host:port")
def test_another_computer_behind_a_jump_host(real: Real) -> None:
    """It is its own jump host, so both have the same key."""
    assert SERVER
    direct = _another("Linux", SERVER, os.environ.get("NX_SERVER_KEY"))
    new = replace(direct, jump_host=direct.host, jump_port=direct.port, jump_user=direct.user)
    server_id = real.servers.add(new).id
    for is_jump_host in (True, False):
        shown = real.servers.check(server_id)
        assert shown.key, shown.problem
        assert shown.key.is_jump_host is is_jump_host
        real.servers.confirm_key(server_id, shown.key.fingerprint)
    found = real.servers.check(server_id)
    assert found.state is ServerState.NO_SOFTWARE, found.problem


@pytest.mark.needs_gpu
@pytest.mark.skipif(GPU_SERVER is None, reason="set NX_GPU_SERVER=user@host:port")
@pytest.mark.timeout(3600)
def test_a_tiny_model_trains_on_a_real_gpu_server(real: Real, tmp_path: Path) -> None:
    assert GPU_SERVER
    server_id = real.equip(_another("GPU server", GPU_SERVER, os.environ.get("NX_GPU_SERVER_KEY")))
    real.train(server_id, TargetKind.SSH, _model_for_another(tmp_path))
    real.servers.remove(server_id, also_there=True)
