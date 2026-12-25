"""The engine of scenario 2: `python engine.py`. `offline.ts` starts it.

It is the real engine with its real modules, on a computer without a network. On Linux it takes the network away from
itself, and so from every program that it starts: the kernel gives it a network namespace with nothing but 127.0.0.1.
On Windows and macOS a person has to turn the network off first.

`NX_OFFLINE_FILES` names the folder that `prepare.py` filled. It prints one line with its address, and then takes orders,
one on a line. After each one it writes what it knows about the network into the file `NX_OFFLINE_LOG`. It stops when
its standard input ends.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from unittest.mock import patch

import psutil
import uvicorn
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings

FILES = Path(os.environ.get("NX_OFFLINE_FILES", "missing"))
REAL = frozenset({"datasets", "evaluation", "serving", "training"})
"""Some of them are still switched off in the app."""

SNMP = Path("/proc/net/snmp")
"""What the kernel counted in this network. https://docs.kernel.org/networking/snmp_counter.html"""


def unplug() -> None:
    """Take the network away, for good, from this process and every program that it starts."""
    if sys.platform != "linux" or len(os.listdir("/proc/self/task")) > 1:
        return
    try:
        os.unshare(os.CLONE_NEWNET | (0 if os.geteuid() == 0 else os.CLONE_NEWUSER))
    except OSError:  # Some systems let nobody but the administrator do this.
        return
    # The new network has only 127.0.0.1, and it is down. See man 7 netdevice.
    get_flags, set_flags, up = 0x8913, 0x8914, 0x1
    import fcntl

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as any_socket:
        asked = fcntl.ioctl(any_socket, get_flags, struct.pack("16sh", b"lo", 0))
        flags = struct.unpack("16sh", asked)[1]
        fcntl.ioctl(any_socket, set_flags, struct.pack("16sh", b"lo", flags | up))


def networks() -> list[str]:
    """The networks of this computer, without the one that only leads to itself."""
    mine = {socket.AF_INET: ("127.",), socket.AF_INET6: ("::1", "fe80::1%lo")}
    states = psutil.net_if_stats()
    return sorted(
        name
        for name, addresses in psutil.net_if_addrs().items()
        # A second address of a device has the name of the device and a number behind it.
        if states[name.partition(":")[0]].isup
        and any(
            address.family in mine and not address.address.startswith(mine[address.family])
            for address in addresses
        )
    )


def attempts() -> int | None:
    """How often any program in this network tried to send something out, and found no way. That includes the questions
    for a name. Only Linux counts it."""
    if not SNMP.is_file():
        return None
    names, numbers = (line.split() for line in SNMP.read_text().splitlines() if line[:3] == "Ip:")
    found = int(numbers[names.index("OutNoRoutes")])
    if (six := SNMP.with_name("snmp6")).is_file():
        found += int(dict(line.split() for line in six.read_text().splitlines())["Ip6OutNoRoutes"])
    return found


def knock() -> None:
    """Let another program try to get out once, to show that the kernel counts it. The app itself would be stopped by
    its own guard before that. RFC 5737: the address belongs to nobody."""
    script = "import socket; socket.socket().connect_ex(('192.0.2.1', 443))"
    subprocess.run([sys.executable, "-I", "-c", script], check=True, timeout=60)


def main(begin: Callable[[], Mapping[str, Callable[[], None]]] = lambda: {}) -> None:
    """`begin` runs as soon as the network is gone, and returns more orders with what they do."""
    # The browser is outside, and reaches the engine through this one socket.
    door = socket.create_server(("127.0.0.1", 0))
    unplug()
    orders = {"look": lambda: None, "knock": knock, **begin()}
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
    ):
        settings = Settings(data_dir=Path(folder) / "data", allow_fakes=True, enable_modules=REAL)
        if (key := FILES / "development.key").is_file():
            (settings.data_dir / "packs").mkdir(parents=True)
            shutil.copy(key, settings.data_dir / "packs")
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        thread = threading.Thread(target=server.run, args=([door],), daemon=True)
        thread.start()
        while not server.started:
            if not thread.is_alive():
                raise SystemExit("The engine did not start.")
            time.sleep(0.05)
        about = {"url": f"http://127.0.0.1:{door.getsockname()[1]}", "token": settings.token}
        print(json.dumps(about), flush=True)
        for line in sys.stdin:
            orders[line.strip()]()
            seen = {"networks": networks(), "attempts": attempts()}
            Path(os.environ["NX_OFFLINE_LOG"]).write_text(json.dumps(seen), "utf-8")
            print("done", flush=True)
        server.should_exit = True
        thread.join(30)


if __name__ == "__main__":
    main()
