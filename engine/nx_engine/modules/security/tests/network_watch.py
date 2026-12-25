"""Watch what a program and everything it starts connect to. Linux only, with `strace`.

The guard inside the engine sees only what Python code does. This sees every connection, also
those of libraries in C++ or Rust and of other processes.

By hand, for a longer run:

    python -m nx_engine.modules.security.tests.network_watch -- <command> [arguments]
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CALLS = "trace=connect,sendto,sendmsg,sendmmsg"
STRACE = ("strace", "-f", "-qq", "--seccomp-bpf", "-e", CALLS, "-s", "200")

_IPV4 = re.compile(r'sin_port=htons\((\d+)\), sin_addr=inet_addr\("([^"]+)"\)')
_IPV6 = re.compile(r'sin6_port=htons\((\d+)\).*?inet_pton\(AF_INET6, "([^"]+)"')
_RESOLVER = re.compile(r'sun_path="([^"]*systemd/resolve[^"]*)"')
_LINE = re.compile(r"^(\d+)\s+(\w+)\(")


@dataclass(frozen=True, slots=True, order=True)
class Contact:
    address: str
    port: int
    process: str
    """The command that made the contact, as far as it is known."""

    @property
    def leaves_the_computer(self) -> bool:
        """A question to the name service counts too, because it goes on to the outside."""
        if self.port == 53 or self.address.startswith("/"):
            return True
        return not ipaddress.ip_address(self.address).is_loopback


@dataclass(slots=True)
class Watch:
    process: subprocess.Popen[str]
    contacts: list[Contact] = field(default_factory=list)
    """Filled when the program has ended."""
    calls: int = 0
    """How much was seen at all. An answer over an open connection counts too."""

    @property
    def outside(self) -> list[Contact]:
        return sorted({contact for contact in self.contacts if contact.leaves_the_computer})


def can_watch() -> bool:
    if sys.platform != "linux" or shutil.which("strace") is None:
        return False
    tried = subprocess.run(["strace", "-e", CALLS, "true"], capture_output=True, check=False)
    return tried.returncode == 0  # some containers do not allow it


@contextmanager
def watched(
    command: Sequence[str], *, env: Mapping[str, str] | None = None, **options: Any
) -> Iterator[Watch]:
    """Start `command` and watch it until it ends. End it inside the block, or it gets a signal."""
    with tempfile.TemporaryDirectory() as folder:
        notes = Path(folder) / "calls"
        process = subprocess.Popen(
            [*STRACE, "-o", str(notes), "--", *command],
            env=env,
            text=True,
            **options,
        )
        watch = Watch(process)
        try:
            yield watch
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(30)
            text = notes.read_text(encoding="utf-8", errors="replace") if notes.exists() else ""
            watch.contacts.extend(read(text))
            watch.calls = text.count("\n")


def read(text: str) -> Iterator[Contact]:
    for line in text.splitlines():
        start = _LINE.match(line)
        if start is None:
            continue
        process = start.group(1)
        for port, address in [*_IPV4.findall(line), *_IPV6.findall(line)]:
            yield Contact(address.split("%")[0], int(port), process)
        for path in _RESOLVER.findall(line):
            yield Contact(path, 0, process)


def main(arguments: Sequence[str]) -> int:
    with watched(arguments[1:] if arguments[:1] == ["--"] else arguments) as watch:
        watch.process.wait()
    for contact in watch.outside:
        sys.stdout.write(f"{contact.address} port {contact.port} (process {contact.process})\n")
    sys.stdout.write(f"{len(watch.outside)} contacts outside this computer\n")
    return 1 if watch.outside else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
