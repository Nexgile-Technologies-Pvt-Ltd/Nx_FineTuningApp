"""DSK-8: adding, checking, equipping and removing a GPU server. #135.

The server is a real `sshd` on this computer. Its GPUs are made up: small scripts answer in
place of `nvidia-smi` and `docker`."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    Compute,
    PackError,
    PackKind,
    PackMissingError,
    RunState,
    TargetBusyError,
    TargetNotFoundError,
    TargetUnreachableError,
)
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.security import AuditResult, EgressPurpose, EgressRefusedError, Security
from nx_engine.contracts.training import dump_run_file, parse_run_spec
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute import service as module
from nx_engine.modules.compute.models import RunRow
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.servers import place as place_module
from nx_engine.modules.compute.servers.agent import KeyFileError, KeyPasswordError
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.machine import ServerSystem
from nx_engine.modules.compute.servers.saved import (
    KeyDiffersError,
    NewServer,
    ServerHasFilesError,
    ServerInUseError,
    Servers,
    ServerState,
)
from nx_engine.modules.compute.servers.ssh import ServerSettingsError, Ssh
from nx_engine.modules.compute.service import ComputeService
from nx_engine.modules.compute.tests import sample_packs as sample
from nx_engine.modules.compute.tests.test_estimates import Desk as Machines
from nx_engine.modules.compute.tests.test_pack_manager import Setup

from .sample_server import NEEDS_SSHD, Cable, SampleServer, make_key
from .test_runs import ENGINE
from .test_ssh import USER

pytestmark = NEEDS_SSHD
RTX = ("GPU-1", "NVIDIA RTX PRO 6000", 97887, 97300)
SMALL = ("GPU-2", "NVIDIA RTX A2000", 12282, 12100)


class Desk:
    """The app with one GPU server."""

    def __init__(self, folder: Path, database: Database, server: SampleServer) -> None:
        self.folder, self.database, self.server = folder, database, server
        self.packs = Setup(folder / "app")
        self.packs.offer(sample.manifest(gpu=sample.NVIDIA))
        self.security = self.packs.security
        self.reached: list[str] = []
        self.servers = self.start()

    def start(self) -> Servers:
        lists = PackLists(self.packs.folder / "lists")
        store = PackStore(
            self.packs.folder / "packs",
            lambda: self.security.egress.client(EgressPurpose.PACK_DOWNLOAD),
            lists.keys,
            wait=lambda _: None,
        )
        return Servers(
            self.database.session,
            self.database.read_session,
            lambda: self.security,
            lists,
            store.downloads,
            ssh=Ssh(lambda: self.security, agent_socket=lambda: None),
            reached=self.reached.append,
            wait=lambda seconds: None,
        )

    def new(self, **values: Any) -> NewServer:
        new = NewServer(
            name="gpu-1",
            host="127.0.0.1",
            port=self.server.port,
            user=USER,
            key_path=str(self.server.user_key),
            folder=str(self.server.home),
        )
        return replace(new, **values)

    def ready(self, **values: Any) -> str:
        """Added, and its key confirmed."""
        added = self.servers.add(self.new(**values))
        shown = self.servers.check(added.id)
        assert shown.state is ServerState.CONFIRM_KEY and shown.key
        checked = self.servers.confirm_key(added.id, shown.key.fingerprint)
        assert checked.state in (ServerState.NO_SOFTWARE, ServerState.READY), checked.problem
        return added.id

    def equipped(self) -> str:
        server_id = self.ready()
        self.servers.install(server_id)
        found = self.servers.join(server_id)
        assert found.state is ServerState.READY, (found.problem, found.install_problem)
        return server_id

    def run(self, server_id: str, state: RunState, run_id: str = "run-1") -> None:
        """A made-up row of the runs."""
        with self.database.session() as session:
            session.add(
                RunRow(
                    id=run_id,
                    name=f"Sample {run_id}",
                    target_id=server_id,
                    state=state.value,
                    pack_kind="trainer",
                    pack_version="1.0.0",
                    run_dir=str(self.folder / run_id),
                    model_dir=str(self.folder),
                    gpu_seconds=0,
                    created_at=utc_now(),
                )
            )

    def end(self, run_id: str = "run-1") -> None:
        with self.database.session() as session:
            session.get_one(RunRow, run_id).state = RunState.SUCCEEDED.value

    def actions(self) -> list[str]:
        return [entry.action for entry in self.security.audit.entries]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[SampleServer]:
    made = SampleServer(tmp_path / "server")
    made.gpus(RTX)
    yield made
    made.stop()


@pytest.fixture
def desk(tmp_path: Path, workspace: Database, server: SampleServer) -> Iterator[Desk]:
    made = Desk(tmp_path, workspace, server)
    yield made
    made.servers.close()


# --- add and check ----------------------------------------------------------


def test_add_confirm_and_check(desk: Desk) -> None:
    desk.server.program("docker", 'case "$1" in version) echo 28.1.1;; esac')
    desk.server.program("nvidia-ctk", "")
    added = desk.servers.add(desk.new())
    assert (added.state, added.checked) == (ServerState.NOT_CHECKED, None)
    assert added.removes_runs  # The safe choice comes first.
    shown = desk.servers.check(added.id)
    assert shown.state is ServerState.CONFIRM_KEY
    assert shown.key and shown.key.fingerprint.startswith("SHA256:") and shown.key.at == "127.0.0.1"
    # Until the user has confirmed, nothing of the user has reached the server.
    assert not desk.server.home.exists()
    with pytest.raises(TargetUnreachableError, match="Nobody has confirmed"):
        desk.servers.open(added.id)
    with pytest.raises(KeyDiffersError):
        desk.servers.confirm_key(added.id, "SHA256:something-else")
    found = desk.servers.confirm_key(added.id, shown.key.fingerprint)
    assert (found.state, found.problem) == (ServerState.NO_SOFTWARE, None)
    assert found.known_key == shown.key.fingerprint
    assert found.checked
    machine = found.checked.looked.machine
    assert [gpu.name for gpu in machine.gpus] == ["NVIDIA RTX PRO 6000"]
    assert machine.gpus[0].driver_version == "580.95.05"
    assert machine.disk_free_bytes and machine.memory_total_bytes and machine.cores
    containers = found.checked.looked.containers
    assert (containers.program, containers.can_use, containers.with_gpu) == (
        "Docker 28.1.1",
        True,
        True,
    )
    assert found.software_offered == "1.0.0" and found.download_bytes
    assert found.software_hosts == ("parts.example.com",)
    assert desk.reached == [added.id]
    assert desk.actions() == ["compute.server_added", "compute.server_key_confirmed"]
    # The next start of the app knows all of this without a connection.
    assert desk.start().get(added.id) == found


def test_the_address_is_allowed_only_for_this_purpose(desk: Desk) -> None:
    desk.servers.add(desk.new())
    rules = [(r.host, r.port, r.purpose) for r in desk.security.egress.rules()]
    assert rules == [("127.0.0.1", desk.server.port, EgressPurpose.TRAINING_SERVER)]


def test_a_changed_key_is_refused_until_it_is_confirmed(desk: Desk) -> None:
    server_id = desk.ready()
    before = desk.servers.get(server_id).known_key
    desk.server.new_host_key()
    found = desk.servers.check(server_id)
    assert found.state is ServerState.KEY_CHANGED
    assert found.problem and "not the one that you confirmed" in found.problem
    assert found.key and found.key.fingerprint != before == found.known_key
    with pytest.raises(TargetUnreachableError):
        desk.servers.open(server_id)
    with pytest.raises(TargetUnreachableError):
        desk.servers.install(server_id)
    again = desk.servers.confirm_key(server_id, found.key.fingerprint)
    assert again.state is ServerState.NO_SOFTWARE
    entry = desk.security.audit.entries[-1]
    assert entry.details["before"] == before


def test_a_key_with_a_password(desk: Desk, tmp_path: Path) -> None:
    key = make_key(tmp_path / "keys" / "id", "geheim ä")
    desk.server.allow(key)
    added = desk.servers.add(desk.new(key_path=str(key)))
    found = desk.servers.check(added.id)
    assert found.state is ServerState.KEY_PASSWORD
    with pytest.raises(KeyPasswordError):
        desk.servers.change(added.id, desk.new(key_path=str(key), key_password="wrong"))
    desk.servers.change(added.id, desk.new(key_path=str(key), key_password="geheim ä"))
    found = desk.servers.check(added.id)
    assert found.state is ServerState.CONFIRM_KEY and found.key and found.has_password
    assert desk.servers.confirm_key(added.id, found.key.fingerprint).state is (
        ServerState.NO_SOFTWARE
    )
    # An empty field keeps it. The log and the table never hold it.
    desk.servers.change(added.id, desk.new(name="gpu-one", key_path=str(key)))
    assert desk.servers.check(added.id).state is ServerState.NO_SOFTWARE
    assert "geheim" not in repr(desk.security.audit.entries)
    assert "geheim" not in repr(desk.new(key_password="geheim ä"))
    desk.servers.remove(added.id)
    assert desk.security.secrets.list() == []


def test_a_jump_host(desk: Desk, tmp_path: Path) -> None:
    jump = SampleServer(tmp_path / "jump")
    jump.allow(desk.server.user_key)
    try:
        new = desk.new(jump_host="127.0.0.1", jump_port=jump.port, jump_user=USER)
        added = desk.servers.add(new)
        # Only the jump host is reached from here, so only it is allowed.
        assert [rule.port for rule in desk.security.egress.rules()] == [jump.port]
        first = desk.servers.check(added.id)
        assert first.key and first.key.is_jump_host
        second = desk.servers.confirm_key(added.id, first.key.fingerprint)
        assert second.state is ServerState.CONFIRM_KEY
        assert second.key and not second.key.is_jump_host
        assert second.key.fingerprint != first.key.fingerprint
        found = desk.servers.confirm_key(added.id, second.key.fingerprint)
        assert found.state is ServerState.NO_SOFTWARE
    finally:
        jump.stop()


def test_what_a_server_can_lack(desk: Desk) -> None:
    server_id = desk.ready()
    desk.server.gpus(RTX, driver="535.10")
    found = desk.servers.check(server_id)
    assert found.state is ServerState.UNFIT
    assert found.problem and "driver is too old" in found.problem and found.next_step
    (desk.server.programs / "nvidia-smi").unlink()
    found = desk.servers.check(server_id)
    assert found.state is ServerState.UNFIT
    assert found.problem == "This server has no NVIDIA GPU that can train."
    with pytest.raises(PackError):
        desk.servers.install(server_id)
    desk.server.program("python3", "echo 'sh: 1: python3: not found' >&2; exit 127")
    found = desk.servers.check(server_id)
    assert found.state is ServerState.UNFIT and found.problem and "Python 3" in found.problem
    desk.server.program("python3", "echo 'nx-helper: this is darwin' >&2; exit 1")
    assert desk.servers.check(server_id).problem == "This server does not run Linux."
    desk.server.stop()
    found = desk.servers.check(server_id)
    assert found.state is ServerState.UNREACHABLE
    assert found.problem and "accepts no SSH connection" in found.problem


def test_a_server_that_ends_programs_at_the_sign_out(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The computer that plays the server can have allowed it for its user.
    monkeypatch.setattr(ServerSystem, "exists", lambda self, path: False)
    desk.server.program("busctl", "echo b true")
    server_id = desk.ready()
    checked = desk.servers.get(server_id).checked
    assert checked
    assert any("enable-linger" in note for note in checked.looked.notes)


def test_wrong_fields(desk: Desk) -> None:
    for values in (
        {"name": " "},
        {"host": "-oProxyCommand=evil"},
        {"host": "a b"},
        {"user": "-l root"},
        {"port": 0},
        {"folder": "relative"},
        {"jump_host": "x\ny"},
    ):
        with pytest.raises(ServerSettingsError):
            desk.servers.add(desk.new(**values))
    assert desk.servers.all() == []
    with pytest.raises(KeyFileError):
        desk.servers.add(desk.new(key_path="/no/such/file", key_password="x"))
    added = desk.servers.add(desk.new(key_path="/no/such/file"))
    found = desk.servers.check(added.id)
    assert found.state is ServerState.UNREACHABLE
    assert found.problem and "cannot be read" in found.problem


def test_a_rule_of_the_company_wins(desk: Desk) -> None:
    desk.security.egress.offline = True
    with pytest.raises(EgressRefusedError):
        desk.servers.add(desk.new())
    assert desk.servers.all() == []


# --- the software -----------------------------------------------------------


def test_the_software_is_sent_from_this_computer(desk: Desk) -> None:
    server_id = desk.ready()
    before = len(desk.packs.server.requests)
    desk.servers.install(server_id)
    found = desk.servers.join(server_id)
    assert (found.state, found.install_problem) == (ServerState.READY, None)
    assert found.checked and found.checked.pack and found.checked.pack.version == "1.0.0"
    root = desk.server.home / "packs" / "trainer" / "1.0.0"
    files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
    # The same files as on this computer, with links as copies.
    assert files == {
        "installed.json",
        "python/bin/python3.12",
        "python/bin/python",
        f"{sample.SITE}/sample_lib/__init__.py",
        f"{sample.SITE}/sample_lib/large.bin",
        f"{sample.SITE}/extra/__init__.py",
        f"{sample.SITE}/sample_lib-1.0.dist-info/METADATA",
        "python/share/data.txt",
    }
    assert os.access(root / "python/bin/python3.12", os.X_OK)
    # The parts came through this computer, and nothing of them is left anywhere.
    assert len(desk.packs.server.requests) == before + 2
    assert not (desk.server.home / "packs" / "arrived").exists()
    assert not list((desk.packs.folder / "packs" / "downloads").iterdir())
    pack = desk.servers.pack(server_id)
    assert (pack.kind, pack.version) == (PackKind.TRAINER, "1.0.0")
    with desk.servers.open(server_id) as link:
        path = desk.servers.access(server_id).python(link, PackKind.TRAINER, "1.0.0")
        assert (desk.server.home / path).is_file()
        with pytest.raises(PackMissingError, match=r"2\.0\.0 is not installed on gpu-1"):
            desk.servers.access(server_id).python(link, PackKind.TRAINER, "2.0.0")


def test_a_damaged_installation_is_made_again(desk: Desk) -> None:
    server_id = desk.equipped()
    root = desk.server.home / "packs" / "trainer" / "1.0.0"
    (root / "python/bin/python3.12").write_bytes(b"")
    found = desk.servers.check(server_id)
    assert found.state is ServerState.NO_SOFTWARE
    assert found.checked and found.checked.packs[0].damaged_files == 1
    with desk.servers.open(server_id) as link, pytest.raises(PackError, match="missing or changed"):
        desk.servers.access(server_id).python(link, PackKind.TRAINER, "1.0.0")
    desk.run(server_id, RunState.RUNNING)
    with pytest.raises(TargetBusyError):
        desk.servers.install(server_id)
    desk.end()
    desk.servers.install(server_id)
    assert desk.servers.join(server_id).state is ServerState.READY


def test_the_installation_goes_on_after_a_break(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_id = desk.ready()
    real, broken = Link.ask, []

    def ask(self: Link, do: str, data: bytes = b"", **values: Any) -> Any:
        if do in ("finish", "unpack", "rename") and do not in broken:
            broken.append(do)
            self.close()
            raise TargetUnreachableError("sample: the line broke")
        return real(self, do, data, **values)

    monkeypatch.setattr(Link, "ask", ask)
    desk.servers.install(server_id)
    found = desk.servers.join(server_id)
    assert (found.state, found.install_problem) == (ServerState.READY, None)
    assert broken == ["finish", "unpack", "rename"]


def test_a_part_that_was_changed_on_the_server(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    server_id = desk.ready()
    real = Link.ask

    def ask(self: Link, do: str, data: bytes = b"", **values: Any) -> Any:
        if do == "unpack":
            (desk.server.home / values["path"]).write_bytes(b"something else")
        return real(self, do, data, **values)

    monkeypatch.setattr(Link, "ask", ask)
    desk.servers.install(server_id)
    found = desk.servers.join(server_id)
    assert found.install_problem and found.state is ServerState.NO_SOFTWARE
    assert not (desk.server.home / "packs" / "trainer" / "1.0.0").exists()


def test_the_server_is_too_full(desk: Desk) -> None:
    desk.packs.offer(sample.manifest(gpu=sample.NVIDIA, installed_size=10**18))
    desk.servers = desk.start()
    server_id = desk.ready()
    desk.servers.install(server_id)
    found = desk.servers.join(server_id)
    assert found.install_problem and "not enough space on gpu-1" in found.install_problem
    assert desk.packs.server.requests == []  # Nothing was loaded for that.


def test_an_installation_that_was_cancelled(desk: Desk) -> None:
    server_id = desk.ready()
    desk.servers.install(server_id)
    desk.servers.cancel_install(server_id)
    found = desk.servers.join(server_id)
    assert found.installing is None
    assert found.state in (ServerState.READY, ServerState.NO_SOFTWARE)
    desk.servers.install(server_id)
    assert desk.servers.join(server_id).state is ServerState.READY


# --- who uses the GPU -------------------------------------------------------


def test_who_uses_the_gpu(desk: Desk) -> None:
    server_id = desk.ready()
    access = desk.servers.access(server_id)
    with desk.servers.open(server_id) as link:
        gpu, others = access.free_gpu(link)
        assert gpu and gpu.id == "GPU-1" and others is None
        desk.server.gpus((RTX[0], RTX[1], RTX[2], 80000))
        apps = desk.server.programs / "apps.csv"
        apps.write_text(f"GPU-1, {os.getpid()}, 17000, /opt/conda/bin/python3\n")
        gpu, others = access.free_gpu(link)
        assert others and others.words == f"python3 of {USER} with 16.6 GB"
        apps.write_text("")  # Its owner is in a container that this user cannot see.
        assert access.free_gpu(link)[1] == replace(others, words="16.9 GB of its memory is in use")
        # A second GPU of the same size is taken, and a smaller one is not.
        desk.server.gpus((RTX[0], RTX[1], RTX[2], 80000), SMALL)
        assert access.free_gpu(link)[1] is not None
        desk.server.gpus((RTX[0], RTX[1], RTX[2], 80000), ("GPU-3", *RTX[1:]))
        gpu, others = access.free_gpu(link)
        assert gpu and gpu.id == "GPU-3" and others is None
        desk.servers.check(server_id)
        desk.servers.choose_gpu(server_id, "GPU-1")
        gpu, others = access.free_gpu(link)
        assert gpu and gpu.id == "GPU-1" and others is not None


def test_an_estimate_counts_with_the_whole_gpu(desk: Desk) -> None:
    """A run starts only when nobody else uses the GPU."""
    server_id = desk.ready()
    desk.server.gpus((RTX[0], RTX[1], 97887, 1000))
    desk.servers.check(server_id)
    _, gpu = desk.servers.machine(server_id)
    # The driver keeps up to 2% for itself.
    assert gpu and gpu.memory_free_bytes == pytest.approx(97887 * 0.98 * 1024**2, rel=1e-6)


def test_the_targets(desk: Desk) -> None:
    server_id = desk.ready()
    (target,) = desk.servers.targets()
    assert (target.id, target.name, target.is_reachable) == (server_id, "gpu-1", True)
    assert target.problem == "The training software is not installed on gpu-1."
    with pytest.raises(PackMissingError):
        desk.servers.pack(server_id)
    with pytest.raises(TargetNotFoundError):
        desk.servers.get("no-such-server")
    added = desk.servers.add(desk.new(name="gpu-2"))
    with pytest.raises(TargetUnreachableError, match="not checked yet"):
        desk.servers.machine(added.id)


# --- files and the end ------------------------------------------------------


def test_the_listing_and_what_can_be_removed(desk: Desk) -> None:
    server_id = desk.equipped()
    home = desk.server.home
    for path in ("models/sample-1/model.safetensors", "runs/run-1/data/train.jsonl"):
        (home / path).parent.mkdir(parents=True)
        (home / path).write_bytes(b"made up")
    desk.run(server_id, RunState.PAUSED)
    items = {item.path: item for item in desk.servers.contents(server_id)}
    assert set(items) == {"packs/trainer/1.0.0", "models/sample-1", "runs/run-1"}
    assert all(item.in_use for item in items.values())
    assert (items["runs/run-1"].files, items["runs/run-1"].bytes) == (1, 7)
    with pytest.raises(ServerInUseError):
        desk.servers.remove_item(server_id, "runs/run-1")
    desk.end()
    left = desk.servers.remove_item(server_id, "runs/run-1")
    assert not (home / "runs" / "run-1").exists()
    assert not any(item.in_use for item in left)
    desk.servers.remove_item(server_id, "models/sample-1")
    assert desk.servers.remove_item(server_id, "packs/trainer/1.0.0") == []
    assert desk.servers.get(server_id).state is ServerState.NO_SOFTWARE
    assert desk.servers.remove_item(server_id, "../../etc") == []  # Only what was listed.


@pytest.mark.parametrize("state", [RunState.QUEUED, RunState.RUNNING, RunState.PAUSED])
def test_a_server_with_an_active_run_stays(desk: Desk, state: RunState) -> None:
    server_id = desk.ready()
    desk.run(server_id, state)
    with pytest.raises(ServerInUseError, match="Sample run-1"):
        desk.servers.remove(server_id, anyway=True)
    with pytest.raises(ServerInUseError):
        desk.servers.change(server_id, desk.new(port=2222))
    desk.servers.change(server_id, desk.new(name="another name"))
    desk.end()
    desk.servers.remove(server_id)
    assert desk.servers.all() == []


def test_files_that_are_left_are_not_forgotten(desk: Desk) -> None:
    server_id = desk.ready()
    desk.run(server_id, RunState.CANCELLED)
    desk.servers.begun("run-1")
    assert desk.servers.with_files() == [server_id]
    with pytest.raises(ServerHasFilesError):
        desk.servers.remove(server_id)
    (desk.server.home / "runs" / "run-1").mkdir(parents=True)
    desk.servers.settled(server_id, "run-1", {"runs/run-1/data/train.jsonl": 7})
    entry = desk.security.audit.entries[-1]
    assert (entry.result, entry.details["files_left"]) == (AuditResult.FAILED, 1)
    assert desk.servers.with_files() == [server_id]
    desk.servers.remove(server_id, also_there=True)
    assert [p for p in desk.server.home.rglob("*") if p.is_file()] == []
    assert desk.servers.with_files() == []


def test_another_address_needs_a_new_check(desk: Desk) -> None:
    server_id = desk.ready()
    cable = Cable(desk.server.port)
    try:
        found = desk.servers.change(server_id, desk.new(port=cable.port))
        assert (found.state, found.known_key) == (ServerState.NOT_CHECKED, None)
        assert desk.servers.check(server_id).state is ServerState.CONFIRM_KEY
    finally:
        cable.close()


# --- the whole module -------------------------------------------------------

API = "/api/v1/compute/servers"


@pytest.fixture
def app(
    client: TestClient, server: SampleServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ComputeService]:
    """The real service with its routes. The pack is made up: its Python starts the fake
    training worker, which trains nothing."""
    python = f"#!/bin/sh\nshift 5\nexec {sys.executable} -m nx_engine.fakes.training $@\n"
    content = sample.tar({"python/bin/python3.12": python.encode()})
    parts = (sample.part("python.tar.gz", content, format="tar", licence="MIT"),)
    lists = Setup(tmp_path / "app")
    lists.server.content["python.tar.gz"] = content
    lists.offer(sample.manifest(gpu=sample.NVIDIA, parts=parts, site=None, prefix=None))
    monkeypatch.setattr(module, "PackLists", lambda **_: PackLists(tmp_path / "app" / "lists"))
    security = lists.security
    registry.current().provide(Security, cast(Security, security))
    environment = {"PYTHONPATH": ENGINE}
    monkeypatch.setattr(security.egress, "worker_environment", lambda: environment)
    monkeypatch.setattr(place_module, "worker_code", lambda kind: b"")
    found = module.create()
    registry.current().provide(Compute, cast(Compute, found))
    registry.current().provide(Catalogue, FakeCatalogue([Machines.model()]))
    registry.current().provide(Datasets, FakeDatasets())
    yield found
    found.stop()


def _form(server: SampleServer) -> dict[str, Any]:
    return {
        "name": "gpu-1",
        "host": "127.0.0.1",
        "port": server.port,
        "user": USER,
        "key_path": str(server.user_key),
        "folder": str(server.home),
    }


def test_from_the_form_to_the_result(
    app: ComputeService,
    client: TestClient,
    server: SampleServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Everything that the screens do, with a real SSH server."""
    # The estimate looks at the disk too, and the one of the computer with the tests can be small.
    disk = (1000 * 1024**3, 500 * 1024**3)
    monkeypatch.setattr(ServerSystem, "disk", lambda self, folder: disk)
    added = client.post(API, json=_form(server))
    assert added.status_code == 201, added.text
    one = f"{API}/{added.json()['id']}"
    shown = client.post(f"{one}/check").json()
    assert shown["state"] == "confirm_key"
    wrong = client.post(f"{one}/confirm-key", json={"fingerprint": "SHA256:other"})
    assert (wrong.status_code, wrong.json()["code"]) == (409, "compute.server_key_differs")
    key = {"fingerprint": shown["key_to_confirm"]["fingerprint"]}
    found = client.post(f"{one}/confirm-key", json=key).json()
    assert found["state"] == "no_software"
    assert found["check"]["machine"]["gpus"][0]["name"] == RTX[1]
    server_id = found["id"]

    spec = Machines().spec(CHAT_VERSION_ID) | {"target": {"kind": "ssh", "id": server_id}}
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.safetensors").write_bytes(b"made up")

    def submit(run_id: str) -> RunState:
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "run.yaml").write_text(dump_run_file(parse_run_spec(spec)))
        app.submit(spec, server_id, run_id=run_id, run_dir=run_dir, model_dir=model)
        app._runs.join(run_id)
        return app.get_run(run_id).state

    with pytest.raises(PackMissingError, match="not installed on gpu-1"):
        submit("run-0")
    assert client.post(f"{one}/software").status_code == 202
    app.servers.join(server_id)
    assert client.get(one).json()["state"] == "ready"
    estimate = app.estimate(spec, server_id)
    assert estimate.target_id == server_id and not estimate.is_blocked
    assert submit("run-1") is RunState.SUCCEEDED, app.get_run("run-1").reason
    assert app.events("run-1")
    # The proof that no data stayed: the listing after the removal, in the activity log.
    entries = cast(FakeSecurity, registry.get(Security)).audit.entries
    proof = [e for e in entries if e.action == "compute.server_run_files_removed"]
    assert [dict(e.details) for e in proof] == [{"run_id": "run-1", "files_left": 0}]
    listing = client.get(f"{one}/files").json()["items"]
    assert [item["kind"] for item in listing] == ["software", "model"]
    target = next(target for target in app.targets() if target.id == server_id)
    assert (target.name, target.is_reachable, target.problem) == ("gpu-1", True, None)
    assert client.get(API).json()["items"][0]["runs"] == []
    left = client.post(f"{one}/files/remove", json={"path": listing[1]["path"]}).json()["items"]
    assert [item["kind"] for item in left] == ["software"]
    assert client.delete(one, params={"also_there": True}).status_code == 204
    assert client.get(one).status_code == 404
    assert not (server.home / "packs").exists()


def test_the_answers_to_mistakes(client: TestClient, server: SampleServer) -> None:
    answer = client.post(API, json=_form(server) | {"host": "a b"})
    assert (answer.status_code, answer.json()["code"]) == (400, "compute.server_settings")
    answer = client.post(API, json=_form(server) | {"key_path": "/no/file", "key_password": "x"})
    assert answer.json()["code"] == "compute.ssh_key"
    assert client.get(API).json() == {"items": []}
    assert client.post(f"{API}/nothing/check").status_code == 404
