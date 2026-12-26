"""A cluster in a network with no way out, and a list of everything that tried to leave it.

    python -m server.tests.closed_network up       # makes it, and says how to use it
    python -m server.tests.closed_network log      # what tried to leave
    python -m server.tests.closed_network down

It needs docker, and nothing else on this computer. Every part is a container in one network without a card:

- `nx-closed`: Kubernetes (k3s). Its way out ends at the wall.
- `nx-closed-wall`: gets every packet for an address outside, writes it down and answers nothing.
- `nx-closed-registry`: the private registry of the customer, with a certificate of their own.
- `nx-closed-desk`: the computer of the person who installs. `helm`, `kubectl` and `python3` in the folder `bin` run there.

The database and the storage of the customer run in the cluster, see `cluster.py`. The images for these and for
Kubernetes are loaded first, because the customer has them before our bundle comes.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .cluster import Failed, _certificates, run

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
NODE, WALL, REGISTRY, DESK = "nx-closed", "nx-closed-wall", "nx-closed-registry", "nx-closed-desk"
KUBERNETES = "rancher/k3s:v1.34.1-k3s1"
OF_KUBERNETES = (  # The list of this version: https://github.com/k3s-io/k3s/releases/tag/v1.34.1%2Bk3s1
    "rancher/local-path-provisioner:v0.0.32",
    "rancher/mirrored-coredns-coredns:1.12.3",
    "rancher/mirrored-library-busybox:1.36.1",
    "rancher/mirrored-pause:3.6",
)
OF_THE_CUSTOMER = ("postgres:17-alpine", "chrislusf/seaweedfs:latest")
REGISTRY_IMAGE = "registry:3"
PYTHON = "python:3.12-slim"
PASSED_ON = ("KUBECONFIG", "NX_API_URL", "NX_API_KEY", "PYTHONPATH", "SSL_CERT_FILE")
"""The programs on the desk get these variables, when they are set. The others are for the SDK."""
HOST = "registry.closed:5000"
"""The address of the private registry."""

START = f"""
set -e
# One end of a cable is the only way out. The wall listens at the other end.
ip link add outside type veth peer name wall
ip addr add 10.99.0.1/24 dev outside
ip link set wall up
ip link set outside up
ip neigh add 10.99.0.254 lladdr 02:00:00:00:00:01 dev outside nud permanent
ip route add default via 10.99.0.254 dev outside
echo "nameserver 10.99.0.254" > /etc/resolv.conf
echo "10.99.0.1 {HOST.split(":")[0]}" >> /etc/hosts
settings=/var/lib/rancher/k3s/agent/etc/containerd
mkdir -p $settings
cp /closed/containerd.toml.tmpl $settings/config-v3.toml.tmpl
exec k3s server --node-ip 10.99.0.1 --write-kubeconfig-mode 644 \
  --disable traefik,metrics-server,servicelb \
  --kubelet-arg=fail-cgroupv1=false --kubelet-arg=eviction-hard= \
  --kubelet-arg=image-gc-high-threshold=100 --kubelet-arg=image-gc-low-threshold=99
"""

CONTAINERD = """imports = ["/closed/containerd.toml"]
{{ template "base" . }}
"""
"""Our own settings on top of those of k3s."""

OF_CONTAINERD = """version = 3
[plugins.'io.containerd.cri.v1.runtime']
  restrict_oom_score_adj = true
"""
"""Some test computers do not let a container ask to be spared when the memory runs out. Pods start there too then."""


def docker(*arguments: str | Path) -> str:
    """Run docker."""
    return run("docker", *arguments).strip()


def up(folder: Path, shared: Path) -> dict[str, str]:
    """Make the network with everything in it. Returns the variables with which `cluster.py` works there.

    `folder` gets its files. `shared` is the folder that the desk sees too, at the same place.
    """
    down()
    folder.mkdir(parents=True, exist_ok=True)
    authority, certificate, key = _certificates([HOST.split(":")[0]])
    for name, content in {
        "start.sh": START,
        "containerd.toml.tmpl": CONTAINERD,
        "containerd.toml": OF_CONTAINERD,
        "ca.crt": authority,
        "tls.crt": certificate,
        "tls.key": key,
        "registries.yaml": f'configs:\n  "{HOST}":\n    tls:\n      ca_file: /closed/ca.crt\n',
    }.items():
        (folder / name).write_text(content, encoding="utf-8")
    _pull(KUBERNETES, *OF_KUBERNETES, *OF_THE_CUSTOMER, REGISTRY_IMAGE, PYTHON)

    images = folder / "images"
    images.mkdir(exist_ok=True)
    # Kubernetes loads what it finds here before it starts the first pod.
    docker("save", "-o", images / "images.tar", *OF_KUBERNETES, *OF_THE_CUSTOMER)

    here = ("-v", f"{folder}:/closed:ro")
    node = ("run", "-d", "--name", NODE, "--network", "none", "--privileged", "--cgroupns", "host")
    docker(
        *(*node, "--tmpfs", "/run", *here),
        *("-v", f"{folder / 'registries.yaml'}:/etc/rancher/k3s/registries.yaml:ro"),
        *("-v", f"{images}:/var/lib/rancher/k3s/agent/images"),
        *("--entrypoint", "sh", KUBERNETES, "/closed/start.sh"),
    )
    _wait_for("the network", lambda: docker("exec", NODE, "ip", "route", "show", "default"))
    inside = ("--network", f"container:{NODE}")
    docker(
        *("run", "-d", "--name", WALL, *inside, "-v", f"{HERE.parent}:/tests:ro"),
        *(PYTHON, "python", "-I", "-u", "/tests/wall.py"),
    )
    docker(
        *("run", "-d", "--name", REGISTRY, *inside, *here),
        *("-e", "REGISTRY_HTTP_TLS_CERTIFICATE=/closed/tls.crt"),
        *("-e", "REGISTRY_HTTP_TLS_KEY=/closed/tls.key"),
        *("-e", "OTEL_TRACES_EXPORTER=none", REGISTRY_IMAGE),
    )
    _wait_for("Kubernetes", lambda: docker("exec", NODE, "kubectl", "get", "node", "-o", "name"))
    images.joinpath("images.tar").unlink()
    config = docker("exec", NODE, "cat", "/etc/rancher/k3s/k3s.yaml")
    (folder / "kubeconfig").write_text(config, encoding="utf-8")
    return _desk(folder, shared, inside)


def _desk(folder: Path, shared: Path, inside: tuple[str, ...]) -> dict[str, str]:
    if sys.platform != "linux":
        raise Failed("The cluster of this test needs Linux.")
    programs = {name: shutil.which(name) for name in ("helm", "kubectl")}
    if missing := [name for name, place in programs.items() if place is None]:
        raise Failed(f"{' and '.join(missing)} is not installed.")
    mounts = [f"{place}:/usr/local/bin/{name}:ro" for name, place in programs.items()]
    mounts += [f"{ROOT}:{ROOT}:ro", f"{shared}:{shared}", f"{folder}:{folder}:ro"]
    docker(
        *("run", "-d", "--init", "--name", DESK, *inside, "--user", f"{os.getuid()}:{os.getgid()}"),
        *("-e", "HOME=/tmp"),
        *(part for mount in mounts for part in ("-v", mount)),
        *(PYTHON, "sleep", "infinity"),
    )
    bin_folder = folder / "bin"
    bin_folder.mkdir(exist_ok=True)
    given = " ".join(f"-e {name}" for name in PASSED_ON)
    for name in (*programs, "python3"):
        file = bin_folder / name
        file.write_text(
            f'#!/bin/sh\nexec docker exec -i {given} -w "$PWD" {DESK} {name} "$@"\n',
            encoding="utf-8",
        )
        file.chmod(0o755)
    return {
        "PATH": f"{bin_folder}{os.pathsep}{os.environ['PATH']}",
        "KUBECONFIG": str(folder / "kubeconfig"),
    }


def give_name(address: str, *names: str) -> None:
    """Let the desk and the node find something under these names, as the name server of a company does."""
    line = f"{address} {' '.join(names)}"
    docker("exec", NODE, "sh", "-c", f"echo '{line}' >> /etc/hosts")


def down() -> None:
    """Remove everything."""
    docker("rm", "-f", "-v", DESK, REGISTRY, WALL, NODE)


def packets() -> list[dict[str, Any]]:
    """Everything that wanted to leave the network, in order.

    Without the two questions with which the name server of Kubernetes tries out its connection, see `wall.py`.
    """
    lines = (json.loads(line) for line in docker("logs", WALL).splitlines())
    return [line for line in lines if "by" not in line]


def _pull(*images: str) -> None:
    have = docker("images", "--format", "{{.Repository}}:{{.Tag}}").splitlines()
    for image in images:
        if image not in have:
            docker("pull", "-q", image)


def _wait_for(what: str, look: Any, *, seconds: float = 90) -> None:
    end = time.monotonic() + seconds
    while True:
        try:
            if look():
                return
        except Failed as error:
            if time.monotonic() > end:
                raise Failed(f"{what} did not start: {error}\n{docker('logs', NODE)}") from None
        time.sleep(1)


def main() -> int:
    """Run one command."""
    folder = ROOT / ".nx/closed-network"
    match sys.argv[1:]:
        case ["up"]:
            print("It is up. To use it:")
            for name, value in up(folder, Path("/tmp")).items():
                print(f'  export {name}="{value}"')
        case ["log"]:
            for packet in packets():
                print(json.dumps(packet))
        case ["down"]:
            down()
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
