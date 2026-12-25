"""Starts the `ssh` of this computer, with settings of our own and nothing else.

The Python libraries for SSH have licences that this project does not use (paramiko:
LGPL-2.1, asyncssh: EPL-2.0). OpenSSH is part of Windows since 2018, of macOS and of Linux, and
it knows what companies use: jump hosts, certificates and many kinds of keys.

`ssh` gets its settings from a file, because settings from the command line do not reach
a jump host (https://man.openbsd.org/ssh#J). The user's own settings are not read.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO

from nx_engine.contracts.compute import ComputeError, TargetUnreachableError
from nx_engine.contracts.security import EgressPurpose, OpenConnection, Security
from nx_engine.modules.compute.runs.processes import clean_environment
from nx_engine.modules.compute.servers.agent import Agent, PrivateKey

CONNECT_SECONDS = 15
ALIVE_EVERY, ALIVE_TIMES = 10, 3
"""Seconds between two questions "are you there", and how many may stay without an answer."""
SERVER, JUMP = "nx-server", "nx-jump"
"""The names in our settings. The real addresses are behind them."""

_HOST = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:.]{2,45}")
_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@\\$-]{0,99}")


class ServerSettingsError(ComputeError):
    code = "compute.server_settings"
    next_step = "Correct the field that is named, then try again."


class SshMissingError(ComputeError):
    code = "compute.ssh_missing"
    next_step = (
        "Install the OpenSSH client. On Windows: Settings, System, Optional features, Add a "
        "feature, OpenSSH Client."
    )


class SignInError(TargetUnreachableError):
    """The server is there, and it does not let the app in."""

    code = "compute.server_sign_in"
    next_step = (
        "Check the user name and the key. The public key has to be in the file "
        "“.ssh/authorized_keys” of this user on the server."
    )


class HostKeyError(TargetUnreachableError):
    """The server shows another key than the one that the user confirmed, or a new one."""

    code = "compute.server_key"
    next_step = "Open the server in Compute, compare its key, and confirm it only when it is right."


@dataclass(frozen=True, slots=True, kw_only=True)
class Stop:
    """One computer on the way: the server, or a jump host in front of it."""

    host: str
    port: int
    user: str
    known_key: str | None = None
    """The key that the user has confirmed, as "ssh-ed25519 AAAA..."."""

    def check(self) -> None:
        """Nothing in these fields may become a setting or an argument of `ssh`."""
        if not _HOST.fullmatch(self.host):
            raise ServerSettingsError(f"“{self.host[:60]}” is not the address of a server.")
        if not _USER.fullmatch(self.user):
            raise ServerSettingsError(f"“{self.user[:60]}” is not a user name.")
        if not 1 <= self.port <= 65535:
            raise ServerSettingsError("The port has to be between 1 and 65535.")


@dataclass(frozen=True, slots=True, kw_only=True)
class Way:
    """How to get to a server."""

    server: Stop
    jump: Stop | None = None
    key: PrivateKey | None = None
    """None means the SSH agent of this computer, which has keys of the user."""

    @property
    def first(self) -> Stop:
        """The only computer to which this one connects. The jump host does the rest."""
        return self.jump or self.server


@dataclass(frozen=True, slots=True, kw_only=True)
class ShownKey:
    """The key that a computer shows."""

    line: str

    @property
    def kind(self) -> str:
        return self.line.split()[0].removeprefix("ssh-").upper()

    @property
    def fingerprint(self) -> str:
        """As `ssh` and `ssh-keygen -l` write it, so that an admin can compare it."""
        return fingerprint(self.line)


def fingerprint(key: str) -> str:
    digest = hashlib.sha256(base64.b64decode(key.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def program() -> str:
    """The `ssh` of the system. Raises SshMissingError."""
    if sys.platform == "win32":
        own = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
        if own.is_file():
            return str(own)
    found = shutil.which("ssh")
    if found is None:
        raise SshMissingError("This computer has no SSH client.")
    return found


class Shell:
    """One running `ssh`, with a program at the other end."""

    def __init__(self, process: subprocess.Popen[bytes], close: Callable[[], None]) -> None:
        self.process = process
        self._close = close
        self._said = b""
        assert process.stdin and process.stdout and process.stderr
        self.requests: IO[bytes] = process.stdin
        self.answers: IO[bytes] = process.stdout
        self._reader = threading.Thread(target=self._listen, args=(process.stderr,), daemon=True)
        self._reader.start()

    def _listen(self, errors: IO[bytes]) -> None:
        for line in errors:
            self._said = (self._said + line)[-8192:]

    def why(self) -> str:
        """What `ssh` said about its end."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(5)
        self._reader.join(2)
        return self._said.decode("utf-8", "replace")

    def close(self) -> None:
        for pipe in (self.requests, self.answers):
            with contextlib.suppress(OSError):
                pipe.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(1)
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self._close()


class Ssh:
    """Opens connections. Each one is allowed and counted by `security.egress`."""

    def __init__(
        self,
        security: Callable[[], Security],
        *,
        agent_socket: Callable[[], str | None] = lambda: os.environ.get("SSH_AUTH_SOCK"),
    ) -> None:
        self._security = security
        self._agent_socket = agent_socket

    def open(self, way: Way, command: str) -> tuple[Shell, OpenConnection]:
        """Run `command` on the server. Raises EgressRefusedError, and SshMissingError."""
        for stop in filter(None, (way.server, way.jump)):
            stop.check()
            if stop.known_key is None:
                raise HostKeyError(f"Nobody has confirmed the key of {stop.host} yet.")
        entrance = self._allowed(way.first)
        connection = entrance.__enter__()
        try:
            folder = self._folder(way, connection.permit.addresses)
            process = self._start(way, folder, command)
        except BaseException:
            entrance.__exit__(None, None, None)
            raise

        def close() -> None:
            process.agent_close()
            shutil.rmtree(folder, ignore_errors=True)
            entrance.__exit__(None, None, None)

        return Shell(process.child, close), connection

    def show_key(self, way: Way) -> tuple[Stop, ShownKey] | None:
        """The first computer on the way whose key is new or has changed, with that key.
        None when all are known. Only the server's key is asked for: nothing about the user
        is sent before it is confirmed."""
        for stop, before in self._stops(way):
            shown = self._ask_key(stop, before, way.key)
            if stop.known_key is None or fingerprint(stop.known_key) != shown.fingerprint:
                return stop, shown
        return None

    @staticmethod
    def _stops(way: Way) -> Iterator[tuple[Stop, Stop | None]]:
        if way.jump:
            yield way.jump, None
        yield way.server, way.jump

    def _ask_key(self, stop: Stop, jump: Stop | None, key: PrivateKey | None) -> ShownKey:
        way = Way(server=stop, jump=jump, key=key)
        with self._allowed(way.first) as connection:
            folder = self._folder(way, connection.permit.addresses, only_ask=True)
            try:
                process = self._start(way, folder, "exit")
                try:
                    _, errors = process.child.communicate(timeout=CONNECT_SECONDS * 3)
                except subprocess.TimeoutExpired:
                    process.child.kill()
                    _, errors = process.child.communicate()
                finally:
                    process.agent_close()
                found = folder / "shown"
                lines = found.read_text("ascii").splitlines() if found.is_file() else []
            finally:
                shutil.rmtree(folder, ignore_errors=True)
        if not lines:
            raise explain(errors.decode("utf-8", "replace"), way)
        return ShownKey(line=" ".join(lines[-1].split()[1:3]))

    def _allowed(self, stop: Stop) -> AbstractContextManager[OpenConnection]:
        host = f"[{stop.host}]" if ":" in stop.host else stop.host
        return self._security().egress.connection(
            f"ssh://{host}:{stop.port}", EgressPurpose.TRAINING_SERVER
        )

    def _folder(self, way: Way, addresses: Sequence[str], *, only_ask: bool = False) -> Path:
        """The settings of one connection. The caller removes the folder."""
        folder = Path(tempfile.mkdtemp(prefix="nx-ssh-"))
        known = [
            f"{name} {stop.known_key}\n"
            for name, stop in ((SERVER, way.server), (JUMP, way.jump))
            if stop and stop.known_key and not (only_ask and name == SERVER)
        ]
        (folder / "known").write_text("".join(known), "ascii")
        (folder / "config").write_text(_settings(way, addresses, only_ask=only_ask), "utf-8")
        return folder

    def _start(self, way: Way, folder: Path, command: str) -> _Process:
        environment = clean_environment({"LC_ALL": "C"})
        agent = Agent(way.key, folder) if way.key else None
        address = agent.address if agent else self._agent_socket()
        if address:
            environment["SSH_AUTH_SOCK"] = address
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            child = subprocess.Popen(
                [program(), "-T", "-F", "config", SERVER, command],
                cwd=folder,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=flags,
                start_new_session=sys.platform != "win32",
            )
        except OSError as error:
            if agent:
                agent.close()
            raise SshMissingError(f"SSH cannot be started ({error.strerror}).") from None
        return _Process(child, agent.close if agent else lambda: None)


@dataclass(frozen=True, slots=True)
class _Process:
    child: subprocess.Popen[bytes]
    agent_close: Callable[[], None]


def _settings(way: Way, addresses: Sequence[str], *, only_ask: bool) -> str:
    """The file for `ssh -F`. See https://man.openbsd.org/ssh_config."""
    # The guard has looked the name up. A second answer could lead somewhere else.
    first = replace(way.first, host=addresses[0]) if addresses else way.first
    lines = []
    if way.jump:
        lines += [*_stop(JUMP, first), "  StrictHostKeyChecking yes"]
        lines += ["  UserKnownHostsFile known"]
    lines += _stop(SERVER, way.server if way.jump else first)
    if way.jump:
        lines += [f"  ProxyJump {JUMP}"]
    if only_ask:
        # Take the key, write it down, and send nothing about the user.
        lines += ["  StrictHostKeyChecking accept-new", "  UserKnownHostsFile shown"]
        lines += ["  PreferredAuthentications none"]
    else:
        lines += ["  StrictHostKeyChecking yes", "  UserKnownHostsFile known"]
    lines += [
        "Host *",
        "  GlobalKnownHostsFile none",
        "  HashKnownHosts no",
        "  UpdateHostKeys no",
        "  CheckHostIP no",
        "  BatchMode yes",
        "  IdentityFile none",
        "  ForwardAgent no",
        "  ForwardX11 no",
        "  PermitLocalCommand no",
        "  ControlMaster no",
        "  ControlPath none",
        f"  ConnectTimeout {CONNECT_SECONDS}",
        f"  ServerAliveInterval {ALIVE_EVERY}",
        f"  ServerAliveCountMax {ALIVE_TIMES}",
        "  Compression no",
        "  LogLevel ERROR",
    ]
    return "\n".join(lines) + "\n"


def _stop(name: str, stop: Stop) -> list[str]:
    return [
        f"Host {name}",
        f"  HostName {stop.host}",
        f"  HostKeyAlias {name}",
        f"  Port {stop.port}",
        f"  User {stop.user}",
    ]


def explain(said: str, way: Way) -> TargetUnreachableError:
    """Words for what `ssh` said. It speaks English because of LC_ALL."""
    server = way.server.host
    where = f"the jump host {way.jump.host}" if way.jump else server
    if "Host key verification failed" in said or "HOST IDENTIFICATION HAS CHANGED" in said:
        at = where if JUMP in said else server
        return HostKeyError(
            f"The key of {at} is not the one that you confirmed. The server may have been "
            "installed again, or somebody else answers in its place."
        )
    if "Permission denied" in said or "Too many authentication failures" in said:
        at = server if f"@{server}:" in said else where
        return SignInError(f"{_start(at)} does not accept this user and key.")
    if "Unable to negotiate" in said:
        return TargetUnreachableError(
            f"{server} and this computer have no way to encrypt in common.",
            next_step="Update the SSH server. The one that runs there is too old.",
        )
    if "open failed" in said or "stdio forwarding failed" in said:
        return TargetUnreachableError(
            f"The jump host was reached, but {server} does not answer it.",
            next_step="Check that the server is on, and that the jump host may connect to it.",
        )
    if "Connection refused" in said:
        return TargetUnreachableError(
            f"{_start(where)} is on, but it accepts no SSH connection on this port.",
            next_step="Check the port, and that the SSH server runs there.",
        )
    if "Could not resolve hostname" in said:
        return TargetUnreachableError(f"The name of {where} is not known.")
    if "timed out" in said or "No route to host" in said or "unreachable" in said:
        return TargetUnreachableError(
            f"{_start(where)} does not answer.",
            next_step="Check that the server is on, and that this computer is in its network, for "
            "example with the VPN. Then try again.",
        )
    return TargetUnreachableError(f"The connection to {where} was lost.")


def _start(words: str) -> str:
    return words[0].upper() + words[1:] if words.startswith("the ") else words
