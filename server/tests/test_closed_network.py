"""Installs, uses and updates the server in a network with no way out, and looks at what tried to leave it.

They run when `NX_TEST_CLOSED_NETWORK=1`. They need docker, `helm`, `kubectl` and the images of `build.py`.
The list of the connections goes to `NX_CONNECTION_LOG`, when that names a file.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from nx_engine.modules.catalogue.tests.sample_hub import sample_model, write
from nx_engine.modules.security.supply import release, signing

from server.offline import make as maker

from . import closed_network
from .cluster import NAMESPACE, Cluster, Failed, Installation, Site, eventually, run
from .test_cluster import GREETINGS, state_of

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NX_TEST_CLOSED_NETWORK") != "1", reason="NX_TEST_CLOSED_NETWORK is not 1"
    ),
    pytest.mark.slow,
    pytest.mark.timeout(900),
]

PASSWORD = "a made-up password for the key"
OUTSIDE = "192.0.2.77"
"""An address that belongs to nobody (RFC 5737)."""


class Customer:
    """What the person who installs has: our tool, the bundles, and a computer in the closed network."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.bundles: dict[str, Path] = {}
        self.tool = folder / maker.TOOL

    def receive(self, version: str, image: str, key: bytes) -> None:
        """Make the bundle of a version, as our release build does. Its model is made up and can answer nothing."""
        write(self.folder / "made-up-model", sample_model(LICENSE=b"Made up for tests.\n"))
        plan = self.folder / f"{version}.toml"
        plan.write_text(
            f'version = "{version}"\nserver = "{image}"\n\n[[models]]\n'
            'id = "made-up-base"\nrole = "base model"\nfolder = "made-up-model"\n',
            encoding="utf-8",
        )
        build = release.Build("0" * 40, "https://example.com/made-up-run")
        target = self.folder / f"bundle-{version}"
        self.bundles[version] = maker.make(
            plan, target, now=datetime.now(UTC), build=build, key=key
        )

    def use(self, *arguments: str | Path) -> str:
        """Use our tool in the closed network."""
        return run("python3", self.tool, *arguments, folder=self.folder)

    def load(self, bundle: Path) -> str:
        """Load a bundle into the private registry. Leaves the file with the settings for Helm."""
        where = ("--registry", f"{closed_network.HOST}/ai", "--ca", self.folder / "network/ca.crt")
        return self.use("load", bundle, *where)


@pytest.fixture(scope="module")
def customer(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Customer]:
    folder = tmp_path_factory.mktemp("closed")
    with pytest.MonkeyPatch.context() as patch:
        made = {role: signing.new_key(PASSWORD) for role in ("current", "spare")}
        keys = folder / "keys.json"
        entries = [
            {"id": key_id, "ed25519": public, "role": role, "since": "2026-12-25"}
            for role, (_, key_id, public) in made.items()
        ]
        keys.write_text(json.dumps({"keys": entries}), encoding="utf-8")
        known = signing.read_keys(keys)
        patch.setattr(signing, "read_keys", lambda: known)
        patch.setenv("NX_RELEASE_KEY_PASSWORD", PASSWORD)
        there = Customer(folder)
        there.receive("0.1.0", "nx-server:dev", made["current"][0])
        there.receive("0.2.0", "nx-server:next", made["current"][0])
        maker.make_tool(there.tool, keys)

        # From here on, everything happens in the closed network.
        base = tmp_path_factory.getbasetemp()
        for name, value in closed_network.up(folder / "network", base).items():
            patch.setenv(name, value)
        try:
            yield there
        finally:
            if log := os.environ.get("NX_CONNECTION_LOG"):
                lines = "".join(f"{json.dumps(it)}\n" for it in closed_network.packets())
                Path(log).write_text(lines, encoding="utf-8")
            closed_network.down()


def follow(nx: Installation, customer: Customer, version: str) -> None:
    """Take the chart and the images of a version from its bundle."""
    nx.chart = customer.bundles[version] / f"chart/nx-server-{version}.tgz"
    nx.image = []
    settings = customer.folder / f"{version}.yaml"
    shutil.move(customer.folder / "offline-values.yaml", settings)
    nx.files = [settings]


def test_the_whole_way_without_internet(customer: Customer, tmp_path: Path) -> None:
    site = Site(Cluster())
    site.cluster.new_namespace(NAMESPACE)
    nx = Installation(site, NAMESPACE, tmp_path)

    customer.load(customer.bundles["0.1.0"])
    follow(nx, customer, "0.1.0")
    nx.install()
    nx.helm("test", nx.name)
    [pod] = nx.account.get(NAMESPACE, "pod")["items"]
    used = {it["image"] for it in pod["spec"]["initContainers"] + pod["spec"]["containers"]}
    assert all(image.startswith(f"{closed_network.HOST}/ai/nx-") for image in used)
    assert len(used) == 2

    # People work with it.
    assert nx.call(GREETINGS, {"name": "Zoë"})[0] == 201
    names = {"name": "Made-up claims", "business_unit": "Made up", "owner_name": "Zoë"}
    _, project = nx.call("/api/v1/projects", names)
    _, batch = nx.call("/api/v1/sources/uploads", {"project_id": project["id"]})
    place = f"/api/v1/sources/uploads/{batch['source_id']}/{batch['batch_id']}"
    text = "This made-up policy covers damage by water. " * 50
    assert nx.call(f"{place}/file?path=policy.txt", text, "PUT")[0] == 204
    _, job = nx.call(f"{place}/finish", method="POST")
    eventually(lambda: state_of(nx, job["job_id"]), lambda it: it == "succeeded")

    # The model of the bundle joins the catalogue.
    _, brought = nx.call("/api/v1/core/server/bundle")
    [model] = brought["models"]
    assert (model["id"], model["role"]) == ("made-up-base", "base model")
    taken = {"folder": model["folder"], "name": "Made-up base", "approved_by": "Zoë"}
    status, load = nx.call("/api/v1/catalogue/import", taken)
    assert status == 202, load
    files = f"/api/v1/catalogue/models/{load['model_id']}/files"
    eventually(lambda: nx.call(files)[1].get("state"), lambda it: it == "here")

    # What is not in the bundle cannot be loaded. The answer names it, and nothing leaves the network.
    status, answer = nx.call("/api/v1/catalogue/import/look", {"repository": "made-up/other"})
    assert status >= 400
    assert "huggingface.co" in json.dumps(answer)

    # The next version, from the next bundle.
    customer.load(customer.bundles["0.2.0"])
    follow(nx, customer, "0.2.0")
    nx.install()
    assert nx.status() == "deployed"
    assert [it["name"] for it in nx.call(GREETINGS)[1]["items"]] == ["Zoë"]
    assert nx.call(files)[1]["state"] == "here"

    assert closed_network.packets() == []


def test_the_wall_sees_what_a_pod_tries(customer: Customer) -> None:
    """Otherwise an empty list would prove nothing."""
    cluster = Cluster()
    [pod, *_] = cluster.get("kube-system", "pod")["items"]
    assert pod
    code = (
        "import socket\n"
        f"for host in ('{OUTSIDE}', 'example.com'):\n"
        "    try: socket.create_connection((host, 443), 2)\n"
        "    except OSError as error: print(type(error).__name__)\n"
    )
    before = len(closed_network.packets())
    pods = cluster.get(NAMESPACE, "pod")["items"]
    name = next(it["metadata"]["name"] for it in pods if it["status"]["phase"] == "Running")
    cluster.kubectl("-n", NAMESPACE, "exec", name, "--", "python", "-I", "-c", code)
    seen = closed_network.packets()[before:]
    assert (OUTSIDE, 443) in {(it["to"], it.get("port")) for it in seen}
    assert "example.com" in {it.get("asked_for") for it in seen}


def test_a_changed_file_never_reaches_the_registry(customer: Customer) -> None:
    bundle = customer.folder / "changed"
    shutil.copytree(customer.bundles["0.1.0"], bundle, copy_function=os.link)
    listed: dict[str, Any] = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    [weights] = [
        it["path"] for it in listed["files"] if it.get("about") == "made-up-base: model.safetensors"
    ]
    content = bytearray((bundle / weights).read_bytes())
    content[-1500] ^= 1
    (bundle / weights).unlink()
    (bundle / weights).write_bytes(content)
    with pytest.raises(Failed, match=r"made-up-base: model\.safetensors"):
        customer.load(bundle)
