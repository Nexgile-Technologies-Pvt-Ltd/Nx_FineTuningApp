"""The connection to a GPU server (#135), with the real `ssh` and a real `sshd`."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import TargetUnreachableError
from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute.servers import link as links
from nx_engine.modules.compute.servers import ssh as settings
from nx_engine.modules.compute.servers.agent import KeyFileError, KeyPasswordError, read_key
from nx_engine.modules.compute.servers.link import Copy, Download, Link, RefusedError, Upload
from nx_engine.modules.compute.servers.ssh import (
    HostKeyError,
    ServerSettingsError,
    SignInError,
    Ssh,
    Stop,
    Way,
)

from .sample_server import NEEDS_SSHD, Cable, SampleServer, make_key

pytestmark = NEEDS_SSHD
USER = (
    os.environ.get("USER")
    or subprocess.run(["id", "-un"], capture_output=True, text=True, check=False).stdout.strip()
)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[SampleServer]:
    made = SampleServer(tmp_path / "server")
    yield made
    made.stop()


@pytest.fixture
def security() -> FakeSecurity:
    made = FakeSecurity()
    return made


@pytest.fixture
def ssh(security: FakeSecurity) -> Ssh:
    return Ssh(lambda: security, agent_socket=lambda: None)


def way_to(server: SampleServer, ssh: Ssh, *, port: int | None = None) -> Way:
    """The way to this server, after the user has confirmed its key."""
    ssh._security().egress.allow(
        "127.0.0.1", port or server.port, EgressPurpose.TRAINING_SERVER, internal=True
    )
    way = Way(
        server=Stop(host="127.0.0.1", port=port or server.port, user=USER),
        key=read_key(server.user_key, None),
    )
    found = ssh.show_key(way)
    assert found is not None
    return replace(way, server=replace(way.server, known_key=found[1].line))


def test_a_new_key_is_shown_and_not_trusted(server: SampleServer, ssh: Ssh) -> None:
    way = way_to(server, ssh)
    unknown = replace(way, server=replace(way.server, known_key=None))
    with pytest.raises(HostKeyError, match="Nobody has confirmed"):
        ssh.open(unknown, "true")
    found = ssh.show_key(unknown)
    assert found
    said = subprocess.run(
        ["ssh-keygen", "-l", "-f", f"{server.host_key}.pub"], capture_output=True, text=True
    ).stdout
    assert found[1].fingerprint == said.split()[1]
    assert found[1].kind == "ED25519"
    # Nothing about the user was sent for that.
    assert "authorized" not in (server.folder / "sshd.log").read_text()
    assert ssh.show_key(way) is None


def test_a_changed_key_is_refused(server: SampleServer, ssh: Ssh) -> None:
    way = way_to(server, ssh)
    Link.open(ssh, way, str(server.home)).close()
    server.new_host_key()
    with pytest.raises(HostKeyError, match="not the one that you confirmed"):
        Link.open(ssh, way, str(server.home))
    found = ssh.show_key(way)
    assert found and found[1].line != way.server.known_key


@pytest.mark.parametrize("kind", ["ed25519", "ecdsa", "rsa"])
def test_a_key_with_a_password(server: SampleServer, ssh: Ssh, tmp_path: Path, kind: str) -> None:
    key = make_key(tmp_path / "keys" / kind, "geheim ä", kind)
    with pytest.raises(KeyPasswordError, match="has a password"):
        read_key(key, None)
    with pytest.raises(KeyPasswordError, match="wrong"):
        read_key(key, "something else")
    way = replace(way_to(server, ssh), key=read_key(key, "geheim ä"))
    with pytest.raises(SignInError, match="does not accept"):
        Link.open(ssh, way, str(server.home))
    server.allow(key)
    with Link.open(ssh, way, str(server.home)) as link:
        assert link.hello.system == "Linux"
        assert link.hello.root == str(server.home)


def test_the_wrong_file_as_a_key(server: SampleServer, tmp_path: Path) -> None:
    with pytest.raises(KeyFileError, match="public key"):
        read_key(Path(f"{server.user_key}.pub"), None)
    with pytest.raises(KeyFileError, match="cannot be read"):
        read_key(tmp_path / "nothing", None)
    (tmp_path / "putty").write_text("PuTTY-User-Key-File-3: ssh-ed25519\n")
    with pytest.raises(KeyFileError, match="PuTTY"):
        read_key(tmp_path / "putty", None)
    (tmp_path / "text").write_text("hello")
    with pytest.raises(KeyFileError, match="no private key"):
        read_key(tmp_path / "text", None)


def test_the_agent_of_the_computer(server: SampleServer, security: FakeSecurity) -> None:
    said = subprocess.run(["ssh-agent", "-s"], capture_output=True, text=True, check=True).stdout
    place = said.split("SSH_AUTH_SOCK=")[1].split(";")[0]
    process = int(said.split("SSH_AGENT_PID=")[1].split(";")[0])
    try:
        environment = {**os.environ, "SSH_AUTH_SOCK": place}
        subprocess.run(["ssh-add", "-q", str(server.user_key)], env=environment, check=True)
        ssh = Ssh(lambda: security, agent_socket=lambda: place)
        way = replace(way_to(server, ssh), key=None)
        Link.open(ssh, way, str(server.home)).close()
    finally:
        os.kill(process, 15)


def test_a_jump_host(server: SampleServer, ssh: Ssh, tmp_path: Path) -> None:
    gate = SampleServer(tmp_path / "gate")
    try:
        gate.allow(server.user_key)
        direct = way_to(server, ssh)
        ssh._security().egress.allow(
            "127.0.0.1", gate.port, EgressPurpose.TRAINING_SERVER, internal=True
        )
        jump = Stop(host="127.0.0.1", port=gate.port, user=USER)
        behind = replace(direct.server, host="localhost")
        way = replace(direct, server=replace(behind, known_key=None), jump=jump)
        # First the key of the jump host, then that of the server behind it.
        first = ssh.show_key(way)
        assert first and first[0] is jump
        way = replace(way, jump=replace(jump, known_key=first[1].line))
        second = ssh.show_key(way)
        assert second and second[0] is way.server
        assert second[1].line == direct.server.known_key
        way = replace(way, server=behind)
        with Link.open(ssh, way, str(server.home)) as link:
            assert link.files("") == {}
        server.allow(server.host_key)
        with pytest.raises(SignInError, match=r"^localhost does not accept"):
            Link.open(ssh, way, str(server.home))
        server.stop()
        with pytest.raises(TargetUnreachableError, match="The jump host was reached"):
            Link.open(ssh, way, str(server.home))
        gate.allow(gate.user_key)
        with pytest.raises(SignInError, match=r"The jump host 127\.0\.0\.1 does not accept"):
            Link.open(ssh, way, str(server.home))
        gate.new_host_key()
        with pytest.raises(HostKeyError, match="key of the jump host"):
            Link.open(ssh, way, str(server.home))
    finally:
        gate.stop()


def test_a_server_that_is_off(server: SampleServer, ssh: Ssh) -> None:
    way = way_to(server, ssh)
    server.stop()
    with pytest.raises(TargetUnreachableError, match="accepts no SSH connection"):
        Link.open(ssh, way, str(server.home))


@pytest.mark.parametrize(
    ("host", "user"),
    [("-oProxyCommand=x", "a"), ("a b", "a"), ("a\nProxyCommand x", "a"), ("a", "b\nUser c")],
)
def test_an_address_is_never_a_setting(ssh: Ssh, host: str, user: str) -> None:
    with pytest.raises(ServerSettingsError):
        ssh.open(Way(server=Stop(host=host, port=22, user=user, known_key="x y")), "true")


def test_an_address_needs_a_permission(server: SampleServer, ssh: Ssh) -> None:
    way = way_to(server, ssh)
    egress = ssh._security().egress
    for rule in egress.rules():
        egress.take_back(rule.id)
    with pytest.raises(Exception, match=r"127\.0\.0\.1"):
        Link.open(ssh, way, str(server.home))


def test_nothing_is_left_on_this_computer(
    server: SampleServer, ssh: Ssh, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as place:  # A Mac refuses a long path here.
        monkeypatch.setattr("tempfile.tempdir", place)
        with Link.open(ssh, way_to(server, ssh), str(server.home)):
            folders = list(Path(place).iterdir())
            assert len(folders) == 1 and folders[0].stat().st_mode & 0o077 == 0
            for file in folders[0].iterdir():
                assert "PRIVATE" not in (file.read_text() if file.is_file() else "")
        assert list(Path(place).iterdir()) == []


# --- requests and files ---


@pytest.fixture
def link(server: SampleServer, ssh: Ssh) -> Iterator[Link]:
    with Link.open(ssh, way_to(server, ssh), str(server.home)) as opened:
        yield opened


def test_the_helper_stays_in_its_folder(link: Link, server: SampleServer) -> None:
    link.write("a/b.txt", b"x")
    assert link.files("") == {"a/b.txt": 1}
    assert (server.home / "a" / "b.txt").stat().st_mode & 0o077 == 0
    for path in ("../x", "/etc/x", "a/../../x"):
        with pytest.raises(RefusedError):
            link.write(path, b"x")
    with pytest.raises(RefusedError):
        link.remove("a/..")
    assert link.remove("a") == {}
    assert link.files("") == {}


def content(size: int) -> bytes:
    return b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(size // 32 + 1))[:size]


@pytest.mark.parametrize("size", [0, 1, links.PIECE, 9 * links.PIECE + 7])
def test_a_file_there_and_back(link: Link, tmp_path: Path, size: int) -> None:
    here = tmp_path / "größe.bin"
    here.write_bytes(content(size))
    Upload([Copy(here=here, there="x/größe.bin", size=size)]).run(link)
    assert link.files("x") == {"größe.bin": size}
    back = tmp_path / "back" / "it.bin"
    Download([Copy(here=back, there="x/größe.bin", size=size)]).run(link)
    assert back.read_bytes() == content(size)


def test_other_questions_during_a_transfer(link: Link, tmp_path: Path) -> None:
    here = tmp_path / "large"
    here.write_bytes(content(30 * links.PIECE))
    upload = Upload([Copy(here=here, there="large", size=here.stat().st_size)])
    steps = 0
    while not upload.step(link, 0.0):
        assert link.ask("find", program="sh")[0]["path"]
        steps += 1
    assert steps > 5
    assert link.files("") == {"large": here.stat().st_size}


@pytest.mark.parametrize("way", [Upload, Download])
def test_a_transfer_goes_on_after_a_break(
    server: SampleServer, ssh: Ssh, tmp_path: Path, way: type[Upload | Download]
) -> None:
    here, size = tmp_path / "large", 40 * links.PIECE
    route = way_to(server, ssh)
    if way is Upload:
        here.write_bytes(content(size))
    else:
        server.home.mkdir()
        (server.home / "large").write_bytes(content(size))
    file = Copy(here=here, there="large", size=size)
    first = Link.open(ssh, route, str(server.home))
    transfer = way([file])
    while transfer.done < size / 2:
        transfer.step(first, 0.0)
    server.stop()
    with pytest.raises(TargetUnreachableError):
        while not transfer.step(first, 0.0):
            pass
    assert not first.is_open
    first.close()
    server.start()
    security = ssh._security()
    before = _through(security)
    with Link.open(ssh, route, str(server.home)) as second:
        way([file]).run(second)  # A new object, as after a restart of the app.
        assert second.files("") == {"large": size}
    assert _through(security) - before < size * 0.75
    assert here.read_bytes() == content(size) == (server.home / "large").read_bytes()


def _through(security: Any) -> int:
    return sum(c.bytes_sent + c.bytes_received for c in security.egress.connections)


def test_a_file_that_was_changed_on_the_way(
    link: Link, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "a"
    here.write_bytes(content(1000))
    monkeypatch.setattr(link, "_send", lambda data, send=link._send: send(data.replace(b"a", b"b")))
    with pytest.raises(Exception, match=r"other content|refused"):
        Upload([Copy(here=here, there="x", size=1000)]).run(link)
    monkeypatch.undo()
    assert link.files("") == {}


def test_a_line_that_is_cut_without_a_word(
    server: SampleServer, ssh: Ssh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALIVE_EVERY", 1)
    monkeypatch.setattr(settings, "ALIVE_TIMES", 2)
    cable = Cable(server.port)
    try:
        link = Link.open(ssh, way_to(server, ssh, port=cable.port), str(server.home))
        cable.pull()
        started = time.monotonic()
        with pytest.raises(TargetUnreachableError, match=r"does not answer|was lost"):
            link.ask("find", program="sh")
        assert time.monotonic() - started < 10
        link.close()
    finally:
        cable.close()
