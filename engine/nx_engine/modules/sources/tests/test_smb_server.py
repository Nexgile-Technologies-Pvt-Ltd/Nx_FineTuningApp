"""The part that speaks SMB. Where Samba is installed, it speaks with a real server that this test
starts on 127.0.0.1. Elsewhere those tests are skipped."""

from __future__ import annotations

import getpass
import inspect
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from smbprotocol.connection import (  # type: ignore[import-untyped]
    Commands,
    Dialects,
    SMB2HeaderRequest,
    SMB2HeaderResponse,
)
from smbprotocol.exceptions import SMBException  # type: ignore[import-untyped]

from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.sources.connect import PASSWORD, open_connector, secret_name
from nx_engine.modules.sources.connectors import smb_share
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    ItemProblemError,
    StoppedError,
)
from nx_engine.modules.sources.connectors.smb import SmbConnector

SMBD = shutil.which("smbd") or shutil.which("smbd", path="/usr/sbin:/usr/local/sbin")
needs_samba = pytest.mark.skipif(
    SMBD is None or sys.platform == "win32", reason="Samba is not installed here"
)
_CONFIG = """\
[global]
  server role = standalone server
  map to guest = {guests}
  guest account = {user}
  passdb backend = tdbsam:{home}/passdb.tdb
  private dir = {home}
  lock directory = {home}
  state directory = {home}
  cache directory = {home}
  pid directory = {home}
  ncalrpc dir = {home}/ncalrpc
  log file = {home}/log
  smb ports = {port}
  interfaces = lo
  bind interfaces only = yes
  disable spoolss = yes
  load printers = no
{more}
[claims]
  path = {folder}
  read only = no
  guest ok = yes
[others]
  path = {folder}
  valid users = root nobody-else
  invalid users = {user}
"""


@dataclass
class Samba:
    home: Path
    port: int = 0
    password: str = "made-up"
    process: str = ""

    @property
    def folder(self) -> Path:
        return self.home / "claims"

    def start(self, more: str = "", guests: str = "Never") -> None:
        user = getpass.getuser()
        (self.home / "smb.conf").write_text(
            _CONFIG.format(
                home=self.home, port=self.port, folder=self.folder, user=user, more=more,
                guests=guests,
            )
        )  # fmt: skip
        subprocess.run(
            ["pdbedit", "-s", self.home / "smb.conf", "-t", "-a", "-u", user],
            input=f"{self.password}\n" * 2, text=True, check=True, capture_output=True,
        )  # fmt: skip
        assert SMBD is not None
        subprocess.run([SMBD, "-D", "-s", self.home / "smb.conf"], check=True, capture_output=True)
        _wait_until(lambda: (self.home / "smbd.pid").exists() and _answers(self.port))
        self.process = (self.home / "smbd.pid").read_text().strip()

    def stop(self) -> None:
        if self.process:
            subprocess.run(["kill", self.process], check=False)
            _wait_until(lambda: not _answers(self.port))
            self.process = ""


@pytest.fixture
def samba(tmp_path: Path) -> Iterator[Samba]:
    samba = Samba(tmp_path, port=_free_port())
    samba.folder.mkdir()
    yield samba
    samba.stop()


@dataclass
class Between:
    """Passes on what the app and the server say, and can cut the line or stop passing."""

    to: int
    port: int = field(default_factory=lambda: _free_port())
    cuts: list[int] = field(default_factory=list)
    """Each connection ends after so many bytes from the server."""
    is_stuck: bool = False
    connections: int = 0
    _listener: socket.socket = field(default_factory=socket.socket)

    def start(self) -> None:
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", self.port))
        self._listener.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def stop(self) -> None:
        self._listener.close()

    def _serve(self) -> None:
        while True:
            try:
                near, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            far = socket.create_connection(("127.0.0.1", self.to))
            limit = self.cuts.pop(0) if self.cuts else None
            for source, target, most in ((near, far, None), (far, near, limit)):
                threading.Thread(
                    target=self._pass, args=(source, target, most), daemon=True
                ).start()

    def _pass(self, source: socket.socket, target: socket.socket, most: int | None) -> None:
        passed = 0
        try:
            while data := source.recv(65536):
                while self.is_stuck:
                    time.sleep(0.01)
                target.sendall(data)
                passed += len(data)
                if most is not None and passed >= most:
                    break
        except OSError:
            pass
        for side in (source, target):
            with closing(side):
                try:
                    side.shutdown(socket.SHUT_RDWR)
                except OSError:
                    continue


@dataclass
class Reader:
    port: int
    waits: list[float] = field(default_factory=list)
    security: FakeSecurity = field(default_factory=FakeSecurity)
    stop: bool = False

    def open(self, **more: Any) -> SmbConnector:
        values = {"password": "made-up", "share": "claims", "user": getpass.getuser(), **more}
        self.security.egress.allow("127.0.0.1", self.port, EgressPurpose.SOURCE_SYNC, internal=True)
        name = secret_name("source-1", PASSWORD)
        self.security.secrets.put(name, values.pop("password"), label="x", screen_path="/")
        address = f"smb://127.0.0.1:{self.port}/{values.pop('share')}"
        access = Access(
            "source-1", self.security, should_stop=lambda: self.stop, sleep=self.waits.append
        )
        connector = open_connector("smb", {"address": address, **values}, access)
        assert isinstance(connector, SmbConnector)
        return connector


def _free_port() -> int:
    with closing(socket.socket()) as found:
        found.bind(("127.0.0.1", 0))
        return int(found.getsockname()[1])


def _answers(port: int) -> bool:
    with closing(socket.socket()) as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _wait_until(is_true: Callable[[], bool]) -> None:
    until = time.monotonic() + 10
    while not is_true():
        assert time.monotonic() < until
        time.sleep(0.02)


# With a real server


@needs_samba
@pytest.mark.parametrize(
    "more", ["", "  server max protocol = SMB2_02", "  server smb encrypt = required"]
)
def test_a_real_server_gives_the_files_of_a_share(samba: Samba, more: str) -> None:
    large = bytes(range(256)) * 12_000
    strange = "Größe & Maß #1 “A” 50% 日本.txt"
    (samba.folder / "in" / "deep").mkdir(parents=True)
    (samba.folder / "in" / "deep" / strange).write_text("made up")
    (samba.folder / "large.bin").write_bytes(large)
    (samba.folder / "in" / "again").symlink_to(samba.folder)
    for number in range(300):
        (samba.folder / "in" / f"{number:03}.txt").write_text(f"made-up claim {number}")
    samba.start(more)
    reader = Reader(samba.port)
    connector = reader.open()
    connector.check()
    items = {item.path: item for item in connector.list_items()}
    assert len(items) == 303
    assert items["in/again"].problem is not None
    assert items["in/007.txt"].size == len("made-up claim 7")
    for path, content in {"large.bin": large, f"in/deep/{strange}": b"made up"}.items():
        with connector.open_item(items[path]) as stream:
            assert stream.read() == content
        again = connector.refresh_item(items[path])
        assert again is not None and again.version == items[path].version
    (place,) = connector.list_places(None)
    assert [found.name for found in connector.list_places(place.id)] == ["in"]
    connection: Any = connector._line._share._connection  # type: ignore[union-attr]
    assert connection.require_signing
    assert connection.supports_encryption or "SMB2" in more
    connector.close()
    (line,) = reader.security.egress.connections
    assert line.bytes_received > len(large)
    assert reader.waits == []


@needs_samba
def test_a_real_server_that_says_no_is_explained(samba: Samba) -> None:
    (samba.folder / "a.txt").write_text("made up")
    samba.start()
    for more, code in (
        ({"password": "wrong"}, "keys_not_valid"),
        ({"user": "COMPANY\\nobody-here"}, "keys_not_valid"),
        ({"share": "not-there"}, "place_not_found"),
        ({"share": "others"}, "not_allowed"),
        ({"folder": "not/there"}, "place_not_found"),
    ):
        connector = Reader(samba.port).open(**more)
        with pytest.raises(ConnectionProblemError) as found:
            connector.check()
        assert found.value.code == f"sources.{code}", more
        connector.close()
    connector = Reader(samba.port).open()
    (item,) = connector.list_items()
    (samba.folder / "a.txt").unlink()
    with pytest.raises(ItemProblemError, match="deleted between"), connector.open_item(item):
        pass
    assert connector.refresh_item(item) is None
    connector.close()


@needs_samba
def test_a_real_server_that_only_offers_a_guest_is_refused(samba: Samba) -> None:
    samba.start(guests="Bad User")
    with pytest.raises(ConnectionProblemError, match="as a guest"):
        Reader(samba.port).open(user="nobody-here").check()


@needs_samba
def test_a_real_server_without_encryption_is_not_used_on_the_internet(samba: Samba) -> None:
    samba.start("  server smb encrypt = off")
    Reader(samba.port).open().check()
    reader = Reader(samba.port)
    connector = reader.open(at="internet")
    with pytest.raises(ConnectionProblemError, match="cannot encrypt"):
        connector.check()


@needs_samba
def test_a_line_that_is_cut_goes_on_where_it_was(samba: Samba) -> None:
    large = bytes(range(256)) * 20_000
    (samba.folder / "large.bin").write_bytes(large)
    samba.start()
    between = Between(samba.port, cuts=[2_000_000, 3_000_000])
    between.start()
    reader = Reader(between.port)
    connector = reader.open()
    (item,) = connector.list_items()
    with connector.open_item(item) as stream:
        parts = [stream.read(700_000) for _ in range(8)]
    assert b"".join(parts) == large
    assert between.connections == 3
    assert len(reader.waits) >= 2
    connector.close()
    between.stop()


@needs_samba
def test_a_server_that_stops_answering_is_given_up(
    samba: Samba, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smb_share, "_ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(smb_share, "_LOOK_EVERY_SECONDS", 0.05)
    (samba.folder / "a.txt").write_text("made up")
    samba.start()
    between = Between(samba.port)
    between.start()
    reader = Reader(between.port)
    connector = reader.open()
    connector.check()
    between.is_stuck = True
    with pytest.raises(ConnectionProblemError, match=r"before the sign-in|does not answer"):
        connector.check()

    monkeypatch.setattr(smb_share, "_ANSWER_SECONDS", 60)
    threading.Timer(0.3, lambda: setattr(reader, "stop", True)).start()
    started = time.monotonic()
    with pytest.raises(StoppedError):
        list(connector.list_items())
    assert time.monotonic() - started < 5
    connector.close()
    between.is_stuck = False
    between.stop()


# Without one


def test_a_computer_that_does_not_answer_is_named() -> None:
    reader = Reader(_free_port())
    with pytest.raises(ConnectionProblemError, match="does not answer"):
        reader.open().check()
    assert len(reader.waits) >= 5


def test_a_computer_that_is_no_file_server_is_explained() -> None:
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def hang_up() -> None:
            for _ in range(6):
                caller, _ = listener.accept()
                caller.close()

        threading.Thread(target=hang_up, daemon=True).start()
        with pytest.raises(ConnectionProblemError, match="before the sign-in"):
            Reader(int(listener.getsockname()[1])).open().check()


def test_an_address_that_the_user_did_not_allow_is_not_used() -> None:
    reader = Reader(_free_port())
    connector = reader.open()
    for rule in reader.security.egress.rules():
        reader.security.egress.take_back(rule.id)
    with pytest.raises(ConnectionProblemError) as found:
        connector.check()
    assert found.value.code == "sources.address_refused"


@pytest.mark.parametrize("is_encrypted", [True, False])
def test_an_answer_that_somebody_may_have_changed_is_not_believed(is_encrypted: bool) -> None:
    """The library before 1.18 took an answer without a signature, and without encryption."""
    security = FakeSecurity()
    security.egress.allow("127.0.0.1", 1, EgressPurpose.SOURCE_SYNC, internal=True)
    with security.egress.connection("smb://127.0.0.1:1", EgressPurpose.SOURCE_SYNC) as noted:
        connection = smb_share._PatientConnection(Access("s", security), noted, "127.0.0.1", 1)
    connection.dialect = Dialects.SMB_3_0_2
    connection.session_table[7] = SimpleNamespace(
        encrypt_data=is_encrypted, signing_required=not is_encrypted, signing_key=b"k" * 16
    )
    question = SimpleNamespace(message=SMB2HeaderRequest(), signed=not is_encrypted)
    question.message["command"] = Commands.SMB2_READ
    connection.outstanding_requests[3] = question
    for command in (Commands.SMB2_READ, Commands.SMB2_SESSION_SETUP):
        answer = SMB2HeaderResponse()
        answer["message_id"], answer["command"] = 3, command
        with pytest.raises(SMBException):
            connection.verify_signature(answer, 7)
        if not is_encrypted and command == Commands.SMB2_READ:
            answer["signature"] = connection._generate_signature(
                answer.pack(), b"k" * 16, 3, False, command
            )
            connection.verify_signature(answer, 7)


def test_the_app_only_asks_a_file_server_for_reading() -> None:
    """The server keeps the app to the rights that it asked for when it opened a file."""
    code = inspect.getsource(smb_share)
    rights = set(re.findall(r"AccessMask\.(\w+)", code))
    assert rights == {"FILE_LIST_DIRECTORY", "FILE_READ_ATTRIBUTES", "FILE_READ_DATA"}
    assert set(re.findall(r"CreateDisposition\.(\w+)", code)) == {"FILE_OPEN"}
    options = {"FILE_DIRECTORY_FILE", "FILE_NON_DIRECTORY_FILE", "FILE_SEQUENTIAL_ONLY"}
    assert set(re.findall(r"CreateOptions\.(\w+)", code)) == options
    assert not re.search(r"\.(write|flush|lock|set_info|send_compound)\(", code)
