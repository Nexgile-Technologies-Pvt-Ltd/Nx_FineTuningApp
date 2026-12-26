"""Installs, uses and updates the server in a network with no way out, and looks at what tried to leave it.

They run when `NX_TEST_CLOSED_NETWORK=1`. They need docker, `helm`, `kubectl` and the images of `build.py`.
The list of the connections goes to `NX_CONNECTION_LOG`, when that names a file. `NX_PACK_FOLDER` names a folder that
keeps the software for training and for running models, 0.8 GB, so that a second start does not load it again.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from nx_engine.modules.security.supply import release, signing

from server.offline import make as maker

from . import closed_network, packs
from .cluster import NAMESPACE, Cluster, Failed, Installation, Site, eventually, run
from .test_cluster import GREETINGS, state_of

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NX_TEST_CLOSED_NETWORK") != "1", reason="NX_TEST_CLOSED_NETWORK is not 1"
    ),
    pytest.mark.slow,
    pytest.mark.timeout(1800),
]

PASSWORD = "a made-up password for the key"
OUTSIDE = "192.0.2.77"
"""An address that belongs to nobody (RFC 5737)."""
EXAMPLES = closed_network.ROOT / "docs/api/examples/sample-claims.jsonl"


class Customer:
    """What the person who installs has: our tool, the bundles, and a computer in the closed network."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.bundles: dict[str, Path] = {}
        self.tool = folder / maker.TOOL

    def receive(self, version: str, image: str, key: bytes, software: list[Path]) -> None:
        """Make the bundle of a version, as our release build does. Its model is tiny and knows nothing."""
        plan = self.folder / f"{version}.toml"
        plan.write_text(
            f'version = "{version}"\nserver = "{image}"\n'
            f"packs = {json.dumps([str(file) for file in software])}\n\n[[models]]\n"
            'id = "tiny-base"\nrole = "base model"\nfolder = "tiny-model"\n',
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

    def script(self, nx: Installation, *arguments: str | Path) -> Any:
        """Run `a_customer.py` with the SDK in the closed network. Returns what it found out."""
        own = self.folder / "server.crt"
        own.write_text(nx.authority, encoding="utf-8")
        settings = {
            "NX_API_URL": f"https://{nx.object}:80",
            "NX_API_KEY": nx.token,
            "PYTHONPATH": str(closed_network.ROOT / "sdk"),
            "SSL_CERT_FILE": str(own),
        }
        script = Path(__file__).with_name("a_customer.py")
        said = run(*("python3", script, *arguments), env=settings, folder=self.folder, seconds=1500)
        return json.loads(said)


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
        kept = Path(os.environ.get("NX_PACK_FOLDER") or folder / "packs")
        software = packs.prepare(kept, folder / "software", folder / "tiny-model")
        for version, image in {"0.1.0": "nx-server:dev", "0.2.0": "nx-server:next"}.items():
            signed = packs.build_image(image, software.lists)
            there.receive(version, signed, made["current"][0], software.files)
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
    nx = Installation(site, NAMESPACE, customer.folder)
    settings = (nx.encrypt(), "data.size=10Gi")

    customer.load(customer.bundles["0.1.0"])
    follow(nx, customer, "0.1.0")
    nx.install(*settings)
    nx.helm("test", nx.name)
    pod = nx.pod()
    used = {it["image"] for it in pod["spec"]["initContainers"] + pod["spec"]["containers"]}
    assert all(image.startswith(f"{closed_network.HOST}/ai/nx-") for image in used)
    assert len(used) == 2
    for name in (nx.object, f"{nx.object}-gateway"):
        address = site.cluster.get(NAMESPACE, "service", name)["spec"]["clusterIP"]
        closed_network.give_name(address, name, f"{name}.{NAMESPACE}.svc")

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

    # The software and the model of the bundle.
    _, brought = nx.call("/api/v1/core/server/bundle")
    assert {it["kind"] for it in brought["packs"]} == {"trainer", "model_server"}
    for pack in brought["packs"]:
        install = f"/api/v1/compute/packs/{pack['kind']}/install-from-file"
        status, answer = nx.call(install, {"path": pack["file"]})
        assert status == 202, answer
        # One after the other. Two at the same time can take each other's files away (#15).
        there = partial(state_of_pack, nx, pack["kind"])
        eventually(there, lambda it: it == "ready", seconds=300)
    [model] = brought["models"]
    assert (model["id"], model["role"]) == ("tiny-base", "base model")
    taken = {"folder": model["folder"], "name": "Tiny base", "approved_by": "Zoë"}
    status, load = nx.call("/api/v1/catalogue/import", taken)
    assert status == 202, load
    files = f"/api/v1/catalogue/models/{load['model_id']}/files"
    eventually(lambda: nx.call(files)[1].get("state"), lambda it: it == "here")

    # From a file with examples to an agent that gets answers.
    found = customer.script(nx, "train", EXAMPLES, load["model_id"])
    assert found["run"] == "succeeded", found
    assert set(found["tests"].values()) == {"succeeded"}
    assert len(found["tests"]) == 2
    assert found["gate"] == "not_passed", "The model knows nothing."
    assert found["answer"]["choices"], found

    # What is not in the bundle cannot be loaded. The answer names it, and nothing leaves the network.
    status, answer = nx.call("/api/v1/catalogue/import/look", {"repository": "made-up/other"})
    assert status >= 400
    assert "huggingface.co" in json.dumps(answer)

    # The next version, from the next bundle.
    customer.load(customer.bundles["0.2.0"])
    follow(nx, customer, "0.2.0")
    nx.install(*settings)
    assert nx.status() == "deployed"
    assert [it["name"] for it in nx.call(GREETINGS)[1]["items"]] == ["Zoë"]
    assert nx.call(files)[1]["state"] == "here"
    eventually(lambda: customer.script(nx, "ask"), lambda it: bool(it["choices"]), seconds=300)

    assert closed_network.packets() == []


def state_of_pack(nx: Installation, kind: str) -> str:
    """How far the installation of an add-on pack is."""
    status, found = nx.call("/api/v1/compute/packs")
    assert status == 200, found
    [pack] = [it for it in found["items"] if it["kind"] == kind]
    assert not pack["reason"], pack
    return str(pack["state"])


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
        it["path"] for it in listed["files"] if it.get("about") == "tiny-base: model.safetensors"
    ]
    content = bytearray((bundle / weights).read_bytes())
    content[-1500] ^= 1
    (bundle / weights).unlink()
    (bundle / weights).write_bytes(content)
    with pytest.raises(Failed, match=r"tiny-base: model\.safetensors"):
        customer.load(bundle)
