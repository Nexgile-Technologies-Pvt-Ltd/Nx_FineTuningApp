"""SRV-9 on a real Kubernetes: a copy of a version in a cluster, through the routes of the app.

The cluster and its GPUs may be small and pretended, as docs/decisions/E15.9.md describes. vLLM is
a stand-in, unless `NX_CLUSTER_VLLM` names a container with the real one:

    docker build -t nx-stand-in-vllm:1 -f - engine/nx_engine/modules/serving/tests <<'END'
    FROM python:3.12-slim
    COPY stand_in_vllm_there.py /usr/local/lib/python3.12/site-packages/vllm/entrypoints/cli/main.py
    END
    kind load docker-image nx-stand-in-vllm:1 --name nx
    NX_CLUSTER_TESTS=<kubeconfig> uv run pytest -p no:xdist \\
        engine/nx_engine/modules/serving/tests/test_outside_real_cluster.py

The test makes a namespace and removes it. The app gets the role that it shows, and no more."""

from __future__ import annotations

import base64
import json
import os
import ssl
import time
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from nx_engine.contracts.compute import ClusterAddress, ClusterApi, Compute, PackKind
from nx_engine.core import jobs, registry
from nx_engine.modules.serving.outside import things_there

from .support import SmallComputer, eventually, weights
from .test_chats import BASE, at_the_desk
from .test_outside import MODEL, TOKENIZER
from .test_outside_routes import Office

CONFIG = os.environ.get("NX_CLUSTER_TESTS", "")
IMAGE = os.environ.get("NX_CLUSTER_VLLM", "nx-stand-in-vllm:1")

pytestmark = [
    pytest.mark.slow,
    pytest.mark.timeout(600),
    pytest.mark.skipif(not CONFIG, reason="not run: set NX_CLUSTER_TESTS to a kubeconfig"),
]


class Admin:
    """The administrator of the cluster, with one namespace for the test."""

    def __init__(self, folder: Path) -> None:
        found = yaml.safe_load(Path(CONFIG).read_text(encoding="utf-8"))
        cluster, user = found["clusters"][0]["cluster"], found["users"][0]["user"]
        self.api = cluster["server"]
        self.certificate = base64.b64decode(cluster["certificate-authority-data"]).decode()
        context = ssl.create_default_context(cadata=self.certificate)
        for name in ("client-certificate-data", "client-key-data"):
            (folder / name).write_bytes(base64.b64decode(user[name]))
        context.load_cert_chain(folder / "client-certificate-data", folder / "client-key-data")
        self.http = httpx.Client(base_url=self.api, verify=context, trust_env=False, timeout=30)
        self.everywhere: list[str] = []
        """What is in no namespace, and has to go too."""
        self.namespace = f"nx-test-copies-{int(time.time())}"
        # Kubernetes itself refuses a pod that asks for more than it should.
        labels = {"pod-security.kubernetes.io/enforce": "restricted"}
        self.make(
            "/api/v1/namespaces",
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": self.namespace, "labels": labels},
            },
        )

    def make(self, path: str, thing: Any) -> Any:
        answer = self.http.post(path, json=thing)
        answer.raise_for_status()
        return answer.json()

    def items(self, kind: str, group: str = "/api/v1") -> list[Any]:
        answer = self.http.get(f"{group}/namespaces/{self.namespace}/{kind}")
        answer.raise_for_status()
        found: list[Any] = answer.json()["items"]
        return found

    def is_empty(self, kind: str) -> bool:
        return not self.items(kind)

    def give_role(self, text: str) -> str:
        """What the app shows. Returns the token of the account."""
        account = ""
        for thing in yaml.safe_load_all(text):
            head = "/api" if thing["apiVersion"] == "v1" else "/apis"
            place = f"{head}/{thing['apiVersion']}"
            if "namespace" in thing["metadata"]:
                place += f"/namespaces/{self.namespace}"
            path = f"{place}/{thing['kind'].lower()}s"
            self.make(path, thing)
            if thing["kind"] == "ServiceAccount":
                account = f"{path}/{thing['metadata']['name']}"
            elif "namespace" not in thing["metadata"]:
                self.everywhere.append(f"{path}/{thing['metadata']['name']}")
        wanted = {"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest", "spec": {}}
        return str(self.make(f"{account}/token", wanted)["status"]["token"])

    def change_file(self, claim: str, file: str, content: str) -> None:
        """Somebody who may use the disk writes into it."""
        program = f"open('/files/{file}', 'w').write({content!r})"
        locked = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
        container = {
            "name": "one",
            "image": "python:3.12-slim",
            "command": ["python3", "-c", program],
            "securityContext": locked,
            "volumeMounts": [{"name": "files", "mountPath": "/files"}],
        }
        user = {
            "runAsNonRoot": True,
            "runAsUser": things_there.USER,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        self.make(
            f"/api/v1/namespaces/{self.namespace}/pods",
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {"name": "somebody"},
                "spec": {
                    "restartPolicy": "Never",
                    "securityContext": user,
                    "containers": [container],
                    "volumes": [{"name": "files", "persistentVolumeClaim": {"claimName": claim}}],
                },
            },
        )
        path = f"/api/v1/namespaces/{self.namespace}/pods/somebody"
        eventually(lambda: self.http.get(path).json()["status"]["phase"] == "Succeeded", 120)
        self.http.delete(path)

    def end(self) -> None:
        for path in (*self.everywhere, f"/api/v1/namespaces/{self.namespace}"):
            self.http.delete(path)
        self.http.close()


class Computer(SmallComputer):
    """Programs are stand-ins here too, but the way to a cluster is the real one."""

    real: Compute

    def open_cluster(self, address: ClusterAddress, *, for_questions: bool = False) -> ClusterApi:
        return self.real.open_cluster(address, for_questions=for_questions)


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[Admin]:
    made = Admin(tmp_path)
    yield made
    made.end()


@pytest.fixture
def office(client: TestClient, tmp_path: Path) -> Iterator[Office]:
    computer = Computer(packs={PackKind.MODEL_SERVER: Path("/sample")}, commands={})
    computer.real = registry.get(Compute)
    for desk in at_the_desk(client, tmp_path, computer):
        desk.__class__ = Office
        assert isinstance(desk, Office)
        (desk.base.folder / "config.json").write_text(json.dumps(MODEL))
        (desk.base.folder / "tokenizer_config.json").write_text(json.dumps(TOKENIZER))
        # More than one piece, so that it arrives in several requests.
        large = weights("I am the base") + b" " * 20_000_000
        (desk.base.folder / "model.safetensors").write_bytes(large)
        desk.catalogue.put_local_files(BASE, desk.base.folder)
        yield desk


def test_a_copy_in_a_real_cluster(office: Office, admin: Admin) -> None:
    settings = {
        "kind": "kubernetes",
        "api": admin.api,
        "certificate": admin.certificate,
        "namespace": admin.namespace,
        "region": "own-data-centre",
        "image": IMAGE,
        "memory": os.environ.get("NX_CLUSTER_VLLM_MEMORY", "256Mi"),
    }
    [document] = office.call("POST", "/places/needs", json=settings)["documents"]
    body = {
        "name": "Our cluster",
        "settings": settings,
        "secret": admin.give_role(document["text"]),
    }
    place = office.call("POST", "/places", 201, json=body)
    assert office.call("POST", f"/places/{place['id']}/try") == {"missing_rights": []}

    version = office.released()
    started = time.monotonic()
    copy = office.send(version, place)
    print(f"It answers after {time.monotonic() - started:.0f} s.")
    assert copy["answers"]
    [listed] = office.service.outside_copies()

    def ask(text: str, **more: Any) -> httpx.Response:
        return httpx.post(
            f"{listed.endpoint.base_url}/chat/completions",
            json={"messages": [{"role": "user", "content": text}], **more},
            headers={"Authorization": f"Bearer {listed.endpoint.api_key}"},
            trust_env=False,
            timeout=60,
        )

    assert ask("Who are you?").json()["choices"][0]["message"]["content"] == "I am tuned"
    lines = ask("count to 5", stream=True).text.split("\n\n")
    at = [json.loads(line[6:])["at"] for line in lines if line.startswith("data: {")]
    assert len(at) == 5 and lines[-2] == "data: [DONE]"

    assert office.work(copy, "check").state is jobs.JobState.SUCCEEDED
    assert office.copies()[0]["differences"] == []

    # Somebody changes the adapter, and the pod starts again. It must not load it.
    admin.change_file(copy["name"], "nx-adapter/adapter_model.safetensors", "made up")
    [pod] = [it for it in admin.items("pods") if it["metadata"]["name"].startswith(copy["name"])]
    admin.http.delete(f"/api/v1/namespaces/{admin.namespace}/pods/{pod['metadata']['name']}")

    def refuses() -> bool:
        states = [
            state
            for it in admin.items("pods")
            for state in it["status"].get("initContainerStatuses", ())
            if it["metadata"]["uid"] != pod["metadata"]["uid"]
        ]
        ends = [
            it["state"].get("terminated") or it.get("lastState", {}).get("terminated")
            for it in states
        ]
        return any(end and "was changed" in end.get("message", "") for end in ends)

    eventually(refuses, 180)
    assert ask("Who are you?").status_code >= 500
    checked = office.work(copy, "check")
    [now] = office.copies()
    assert not now["answers"], (checked, now)

    assert office.work(copy, "remove").state is jobs.JobState.SUCCEEDED
    [now] = office.copies()
    assert (now["state"], now["left"], now["things"]) == ("removed", [], [])
    for kind in ("secrets", "services", "persistentvolumeclaims", "pods"):
        eventually(partial(admin.is_empty, kind), 120)
    assert admin.items("deployments", "/apis/apps/v1") == []
    names = {it["metadata"]["name"] for it in admin.items("configmaps")}
    assert names == {"kube-root-ca.crt"}  # Kubernetes makes this one in every namespace.
