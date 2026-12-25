"""Runs LiteLLM, Kong and Portkey in front of our gateway, with the setups in this folder.

    uv run python gateway/setups/try_them.py FOLDER [more words for pytest]

It needs Linux on x86-64, root, uv, node and npm. The other gateways go into FOLDER, which is
outside this repository, and nowhere else: they are no part of our app. FOLDER is about 1 GB.

The tests run without a network, so none of these programs can reach anything. Kong looks for its
files in /usr/local. Only the tests see them there, the computer does not change.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import urllib.request  # egress: for developers only, no part of the app
from pathlib import Path

#: What the guide names as tested. Nothing newer than this day comes with them.
LITELLM = "1.108.30"
KONG = "3.9.3"
KONG_SHA256 = "3b0bcaf6701b02c10fc2afd692f8e4411b981f0ed1b765f3c3b0f036fe373872"
KONG_FROM = (
    "https://packages.konghq.com/public/gateway-39/deb/ubuntu/pool/noble/main/k/ko/"
    f"kong_{KONG}/kong_{KONG}_amd64.deb"
)
PORTKEY = "1.15.2"
#: The one in Portkey's own container. With 1.14.4 and later it fails with every stream.
PORTKEY_SERVER = "1.13.5"
DAY = "2026-12-12"

HERE = Path(__file__).resolve()
TESTS = HERE.parents[1] / "nx_gateway/tests/test_other_gateways.py"


def run(*command: str | Path, **environment: str) -> None:
    subprocess.run([str(part) for part in command], check=True, env=os.environ | environment)


def fetch_litellm(folder: Path) -> None:
    if not folder.exists():
        run("uv", "venv", "--quiet", "--python", "3.12", folder)
    # Only wheels: nothing of these packages runs while they are installed.
    only_wheels = ("--only-binary", ":all:", "--exclude-newer", DAY)
    package = f"litellm[proxy]=={LITELLM}"
    run("uv", "pip", "install", "--quiet", *only_wheels, package, VIRTUAL_ENV=str(folder))


def fetch_kong(folder: Path) -> None:
    if (folder / "root/usr/local/kong").exists():
        return
    folder.mkdir(exist_ok=True)
    with urllib.request.urlopen(KONG_FROM) as answer:  # noqa: S310  # egress: a fixed address
        package = answer.read()
    if hashlib.sha256(package).hexdigest() != KONG_SHA256:
        sys.exit("Kong: the package is not the one that was tested.")
    file = folder / "kong.deb"
    file.write_bytes(package)
    run("dpkg-deb", "--extract", file, folder / "root")


def fetch_portkey(folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    name = "@portkey-ai/gateway"
    package = {
        "private": True,
        "dependencies": {name: PORTKEY},
        "overrides": {name: {"@hono/node-server": PORTKEY_SERVER}},
    }
    (folder / "package.json").write_text(json.dumps(package))
    quiet = ("--ignore-scripts", "--no-audit", "--no-fund", "--silent")
    run("npm", "install", *quiet, f"--before={DAY}", "--prefix", folder)


def closed_off(folder: Path, *words: str) -> None:
    """Runs inside namespaces of its own, with no network but this computer itself."""
    if sys.platform != "linux":
        sys.exit(__doc__)
    turn_on = 0x8914, struct.pack("16sH14x", b"lo", 1)  # SIOCSIFFLAGS with IFF_UP
    with socket.socket() as any_socket:
        fcntl.ioctl(any_socket, *turn_on)
    both = f"lowerdir={folder}/kong/root/usr/local:/usr/local"
    run("mount", "-t", "overlay", "overlay", "-o", both, "/usr/local")
    run(sys.executable, "-m", "pytest", TESTS, *words, NX_OTHER_GATEWAYS=str(folder))


def main() -> None:
    if sys.argv[1:2] == ["--closed-off"]:
        closed_off(Path(sys.argv[2]), *sys.argv[3:])
        return
    if len(sys.argv) < 2 or sys.platform != "linux" or os.geteuid() != 0:
        sys.exit(__doc__)
    folder = Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    fetch_litellm(folder / "litellm")
    fetch_kong(folder / "kong")
    fetch_portkey(folder / "portkey")
    again: tuple[str | Path, ...] = (sys.executable, HERE, "--closed-off", folder, *sys.argv[2:])
    try:
        run("unshare", "--net", "--mount", *again)
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)


if __name__ == "__main__":
    main()
