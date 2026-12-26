"""A Kubernetes cluster in the memory of the test. Its pods are processes on this computer, which
run the programs that the app has sent there. Only vLLM is a stand-in. It knows no more than the
app asks of it. `test_outside_real_cluster.py` does the same with a real cluster."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from nx_engine.contracts.compute import (
    ClusterReply,
    ClusterRightsError,
    TargetUnreachableError,
)
from nx_engine.modules.serving.llama_cpp import free_port

type Thing = dict[str, Any]

STAND_IN = Path(__file__).with_name("stand_in_vllm_there.py")
KEEPER_PORT = 8080


class Pod:
    def __init__(self, thing: Thing, cluster: LittleCluster) -> None:
        self.thing, self._cluster = thing, cluster
        self.ports: dict[int, int] = {}
        """Of its containers, and what they are here."""
        self._running: list[subprocess.Popen[bytes]] = []
        self._ends, self._lock = threading.Event(), threading.Lock()
        self.folder = cluster.folder / thing["metadata"]["name"]
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir()
        thing["status"] = {}
        self.life = threading.Thread(target=self._live, daemon=True)
        self.life.start()

    def _live(self) -> None:
        spec, status = self.thing["spec"], self.thing["status"]
        if self._cluster.has_no_room:
            why = "0/1 nodes are available: 1 Insufficient nvidia.com/gpu."
            status["conditions"] = [{"type": "PodScheduled", "status": "False", "message": why}]
            while self._cluster.has_no_room and not self._ends.wait(0.02):
                pass
            if self._ends.is_set():
                return
            status.pop("conditions")
        self._mount(spec)
        for container in spec.get("initContainers", ()):
            if (process := self._start(container)) is None:
                return
            code = process.wait()
            told = self.folder / "said"
            said = told.read_text(encoding="utf-8") if told.is_file() else ""
            ended = {"terminated": {"exitCode": code, "message": said}}
            status["initContainerStatuses"] = [
                {"name": container["name"], "state": ended, "restartCount": 0}
            ]
            if code:
                return
        for container in spec["containers"]:
            self._start(container)
        while not self._ends.is_set() and not all(
            self._answers(container) for container in spec["containers"]
        ):
            time.sleep(0.05)
        status["conditions"] = [{"type": "Ready", "status": "True"}]

    def _mount(self, spec: Thing) -> None:
        for volume in spec["volumes"]:
            place = self.folder / volume["name"]
            if claim := volume.get("persistentVolumeClaim"):
                self._cluster.disk(claim["claimName"]).mkdir(exist_ok=True)
            elif config := volume.get("configMap"):
                place.mkdir()
                files = self._cluster.things["configmaps"][config["name"]]["data"]
                for name, text in files.items():
                    if name == "keeper_there.py":
                        text = text.replace(f"PORT = {KEEPER_PORT}", f"PORT = {self._port(8080)}")
                    (place / name).write_text(text, encoding="utf-8")
                there = place / "vllm" / "entrypoints" / "cli"
                there.mkdir(parents=True)
                shutil.copyfile(STAND_IN, there / "main.py")
            else:
                place.mkdir()

    def _port(self, port: int) -> int:
        return self.ports.setdefault(port, free_port())

    def _start(self, container: Thing) -> subprocess.Popen[bytes] | None:
        """None when the pod has ended in the meantime."""
        paths = {it["mountPath"]: it["name"] for it in container["volumeMounts"]}
        claims = {
            volume["name"]: volume["persistentVolumeClaim"]["claimName"]
            for volume in self.thing["spec"]["volumes"]
            if "persistentVolumeClaim" in volume
        }

        def here(text: str) -> str:
            def folder(found: re.Match[str]) -> str:
                name = paths[found[0]]
                return str(
                    self._cluster.disk(claims[name]) if name in claims else self.folder / name
                )

            known = "|".join(map(re.escape, paths))
            return re.sub(rf"(?<![\w/])({known})(?=/|$)", folder, text)

        words = [here(word) for word in (*container["command"], *container.get("args", ()))]
        if "--port" in words:
            at = words.index("--port") + 1
            words[at] = str(self._port(int(words[at])))
        env = {"NX_SAY": str(self.folder / "said"), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
        for it in container["env"]:
            if secret := it.get("valueFrom", {}).get("secretKeyRef"):
                env[it["name"]] = self._cluster.things["secrets"][secret["name"]]["stringData"][
                    secret["key"]
                ]
            else:
                env[it["name"]] = here(it["value"])
        with self._lock:
            if self._ends.is_set():
                return None
            process = subprocess.Popen([sys.executable, *words[1:]], env=env)
            self._running.append(process)
        return process

    def _answers(self, container: Thing) -> bool:
        probe = container["readinessProbe"]["httpGet"]
        try:
            answer = self._cluster.http.get(
                f"http://127.0.0.1:{self.ports[probe['port']]}{probe['path']}"
            )
        except httpx.HTTPError:
            return False
        return answer.status_code == 200

    def end(self) -> None:
        with self._lock:
            self._ends.set()
        for process in self._running:
            process.kill()
            process.wait()


class LittleCluster:
    """Put it into `FakeCompute.clusters`, by the address of its API."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.things: dict[str, dict[str, Thing]] = {
            kind: {}
            for kind in (
                "secrets",
                "configmaps",
                "persistentvolumeclaims",
                "pods",
                "services",
                "deployments",
            )
        }
        self.pods: dict[str, Pod] = {}
        self.denied: set[str] = set()
        """Such as "delete secrets"."""
        self.reclaims = "Delete"
        self.has_no_room = False
        self.is_away = False
        self.asked: list[tuple[str, str]] = []
        self.breaks: list[int] = []
        """The next answers of a program are these errors."""
        self.http = httpx.Client(trust_env=False, timeout=30)

    def disk(self, claim: str) -> Path:
        return self.folder / f"disk-{claim}"

    def end(self) -> None:
        for pod in self.pods.values():
            pod.end()
        for pod in self.pods.values():
            pod.life.join(30)
        self.http.close()

    # --- what the app calls ---

    def close(self) -> None:
        """A connection of the app. The cluster stays."""

    def _may(self, verb: str, path: str) -> tuple[str, str]:
        """The kind and the name."""
        self.asked.append((verb, path))
        if self.is_away:
            raise TargetUnreachableError("The made-up cluster does not answer.")
        parts = path.split("/")
        if "namespaces" not in parts:
            return parts[-2], parts[-1]
        kind, name, *_ = [*parts[parts.index("namespaces") + 2 :], "", ""]
        if f"{verb} {kind}" in self.denied:
            raise ClusterRightsError(f"The account may not {verb} {kind} in this namespace.")
        return kind, name

    def get(self, path: str) -> Thing | None:
        kind, name = self._may("get", path)
        if kind == "persistentvolumes":
            return {"spec": {"persistentVolumeReclaimPolicy": self.reclaims}}
        return self.things[kind].get(name)

    def list(self, path: str, labels: Mapping[str, str] | None = None) -> Sequence[Thing]:
        kind, _ = self._may("list", path)
        wanted = (labels or {}).items()
        return [
            it for it in self.things[kind].values() if wanted <= it["metadata"]["labels"].items()
        ]

    def create(self, path: str, thing: Thing) -> Thing | None:
        if path.endswith("/selfsubjectaccessreviews"):
            asked = thing["spec"]["resourceAttributes"]
            part = f"/{asked['subresource']}" if asked["subresource"] else ""
            wanted = f"{asked['verb']} {asked['resource']}{part}"
            return {"status": {"allowed": wanted not in self.denied}}
        kind, _ = self._may("create", path)
        name = thing["metadata"]["name"]
        if name in self.things[kind]:
            return None
        self.things[kind][name] = thing
        if kind == "persistentvolumeclaims":
            thing["spec"]["volumeName"] = f"volume-of-{name}"
        elif kind == "pods":
            self.pods[name] = Pod(thing, self)
        elif kind == "deployments":
            self.new_pod(name)
        return thing

    def new_pod(self, deployment: str) -> None:
        """Also what a cluster does when a computer of it has ended."""
        wanted = self.things["deployments"][deployment]["spec"]["template"]
        name = f"{deployment}-{len(self.pods)}"
        self._end_pods(deployment)
        head = {
            "name": name,
            "labels": wanted["metadata"]["labels"],
            "creationTimestamp": f"2026-12-25T12:00:{len(self.pods):02d}Z",
        }
        thing = {"metadata": head, "spec": wanted["spec"]}
        self.things["pods"][name] = thing
        self.pods[name] = Pod(thing, self)

    def _end_pods(self, deployment: str) -> None:
        for name in list(self.things["pods"]):
            if name.startswith(f"{deployment}-") and not name.endswith("-loader"):
                del self.things["pods"][name]
                self.pods[name].end()

    def apply(self, path: str, thing: Thing) -> Thing:
        raise AssertionError("The app changes nothing there.")

    def delete(self, path: str) -> None:
        kind, name = self._may("delete", path)
        if self.things[kind].pop(name, None) is None:
            return
        if kind == "pods":
            self.pods[name].end()
        elif kind == "deployments":
            self._end_pods(name)
        elif kind == "persistentvolumeclaims":
            shutil.rmtree(self.disk(name), ignore_errors=True)

    def _to(self, path: str) -> str:
        """`/api/v1/namespaces/<namespace>/pods/<name>:<port>/proxy/<path>`"""
        thing, _, rest = path.partition("/proxy")
        kind, _, name = thing.split("/", 5)[5].partition("/")
        name, _, port = name.partition(":")
        if kind == "services":
            wanted = self.things["services"][name]["spec"]["selector"].items()
            name = next(
                pod
                for pod, it in self.things["pods"].items()
                if wanted <= it["metadata"]["labels"].items()
            )
        return f"http://127.0.0.1:{self.pods[name].ports[int(port)]}{rest}"

    def send(
        self,
        method: str,
        path: str,
        content: bytes = b"",
        *,
        headers: Mapping[str, str] | None = None,
        seconds: float = 15.0,
    ) -> tuple[int, bytes]:
        self._may({"PUT": "update", "POST": "create"}.get(method, "get"), path)
        if self.breaks:
            return self.breaks.pop(0), b"made up"
        answer = self.http.request(method, self._to(path), content=content, headers=headers)
        return answer.status_code, answer.content

    @contextmanager
    def stream(
        self, method: str, path: str, content: bytes, *, headers: Mapping[str, str], seconds: float
    ) -> Iterator[ClusterReply]:
        self._may("create", path)
        # The API of a cluster keeps the account of the app for itself.
        rest = {name: text for name, text in headers.items() if name.lower() != "authorization"}
        with self.http.stream(method, self._to(path), content=content, headers=rest) as answer:
            yield _Reply(answer)


class _Reply:
    def __init__(self, answer: httpx.Response) -> None:
        self._answer = answer
        self.status = answer.status_code
        self.headers = dict(answer.headers)

    def pieces(self) -> Iterator[bytes]:
        yield from self._answer.iter_bytes()
