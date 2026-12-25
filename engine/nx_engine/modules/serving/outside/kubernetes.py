"""A Kubernetes cluster of the customer.

The app needs only the API of the cluster. The files go through it to a pod that writes them on a
disk, and questions go through it to the model server. So nothing of the model has an address of
its own outside of the cluster.
https://kubernetes.io/docs/tasks/access-application-cluster/access-cluster-services/
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote

from nx_engine.contracts.compute import (
    ClusterApi,
    ClusterReply,
    ClusterRightsError,
    ComputeError,
    TargetUnreachableError,
)
from nx_engine.contracts.serving import NotTrustedError
from nx_engine.modules.serving.outside import things_there as things
from nx_engine.modules.serving.outside.base import (
    Answer,
    Cancelled,
    Copy,
    PackageFile,
    PlaceError,
    PlaceRightsError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    Sent,
    SentFile,
    StoppedError,
)
from nx_engine.modules.serving.outside.keeper_there import KEY_HEADER, PORT
from nx_engine.modules.serving.outside.settings import KubernetesSettings
from nx_engine.modules.serving.outside.things_there import Thing
from nx_engine.modules.serving.outside.vllm_there import BASE, TUNED

PIECE = 16 * 1024 * 1024
PIECE_SECONDS = 300.0
ANSWER_SECONDS = 600.0
LOOK_EVERY = 2.0
GONE_SECONDS = 120.0
"""How long the app waits until a disk is really gone (proposed)."""
TRIES = 5
"""For one piece of a file. A connection can break off."""
QUESTIONS = {"v1/chat/completions", "v1/completions", "v1/embeddings", "tokenize"}  # llm: names

SECRET, PROGRAM, DISK, LOADER, SERVICE, SERVER = (
    "secret",
    "config map",
    "disk",
    "loader pod",
    "service",
    "deployment",
)
WAY = "way to start"
"""The digest of how the app starts the model server."""
_PLURAL = {
    SECRET: "secrets",
    PROGRAM: "configmaps",
    DISK: "persistentvolumeclaims",
    LOADER: "pods",
    SERVICE: "services",
    SERVER: "deployments",
}
RIGHTS = (
    *(("", plural, verb) for plural in ("secrets", "services") for verb in ("create", "delete")),
    *(
        ("", plural, verb)
        for plural in ("configmaps", "persistentvolumeclaims")
        for verb in ("create", "get", "delete")
    ),
    *(("", "pods", verb) for verb in ("create", "get", "list", "delete")),
    *(("", "pods/proxy", verb) for verb in ("create", "get", "update")),
    ("", "services/proxy", "create"),
    *(("apps", "deployments", verb) for verb in ("create", "get", "delete")),
)
"""Everything that the account needs, in the one namespace. The guide for administrators in
docs/decisions/E15.13.md has them as a role."""


class Kubernetes:
    def __init__(
        self,
        settings: KubernetesSettings,
        cluster: ClusterApi,
        asking: ClusterApi,
        *,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        """Two connections to the same cluster: one for the work, and one for questions."""
        self._settings = settings
        self._cluster = cluster
        self._asking = asking
        self._pause = pause

    def close(self) -> None:
        self._cluster.close()
        self._asking.close()

    # --- before ---

    def missing_rights(self) -> Sequence[str]:
        """The cluster answers this itself.
        https://kubernetes.io/docs/reference/access-authn-authz/authorization/#checking-api-access"""
        missing = []
        for group, resource, verb in RIGHTS:
            name, _, part = resource.partition("/")
            wanted = {"namespace": self._settings.namespace, "verb": verb, "group": group}
            wanted |= {"resource": name, "subresource": part}
            with _explained():
                answer = self._cluster.create(
                    "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews",
                    {
                        "apiVersion": "authorization.k8s.io/v1",
                        "kind": "SelfSubjectAccessReview",
                        "spec": {"resourceAttributes": wanted},
                    },
                )
            if not (answer or {}).get("status", {}).get("allowed"):
                missing.append(f"{verb} {resource}")
        return missing

    # --- sending ---

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        if all((it.name in copy.files) for it in files) and LOADER not in copy.things:
            sent(sum(it.size for it in files))
            return
        self._make(copy, SECRET, things.secret(copy))
        self._make(copy, PROGRAM, things.program(copy, files))
        size = sum(it.size for it in files)
        self._make(copy, DISK, things.disk(copy, self._settings, size))
        self._make(copy, LOADER, things.loader(copy, self._settings))
        pod = things.loader_name(copy)
        self._wait_for(copy, lambda: self._pod(pod), is_cancelled)
        there = self._keeper(copy, pod, "GET", "/sizes")["files"]
        for file in sorted(files, key=lambda it: (it.size, it.name)):
            self._send_one(copy, pod, file, there.get(file.name, -1), sent, is_cancelled)
        copy.waits_for = "The cluster compares the files with their digests."
        found = self._digests(copy, pod, is_cancelled)
        for file in files:
            if found.get(file.name, {}).get("sha256") != file.sha256:
                raise NotTrustedError(
                    f"“{file.name}” did not arrive in the cluster as it was sent.",
                    next_step="Remove this copy, then send the version again.",
                )
            copy.files[file.name] = SentFile(name=file.name, sha256=file.sha256, size=file.size)
        copy.save()
        # The disk can only be on one computer at a time, and the model server needs it now.
        self._delete(copy, LOADER)
        self._until_gone(LOADER, pod)

    def _send_one(
        self,
        copy: Copy,
        pod: str,
        file: PackageFile,
        there: int,
        sent: Sent,
        is_cancelled: Cancelled,
    ) -> None:
        offset = 0
        for piece in file.blocks(PIECE, is_cancelled):
            end = offset + len(piece)
            # The last piece that is there could be half a one. The digests decide at the end.
            if end > there - PIECE:
                self._put(copy, pod, f"/files/{offset}/{quote(file.name)}", piece)
            sent(len(piece))
            offset = end

    def _put(self, copy: Copy, pod: str, path: str, piece: bytes) -> None:
        headers = {
            KEY_HEADER: copy.key,
            "X-Sha256": hashlib.sha256(piece).hexdigest(),
            "Content-Type": "application/octet-stream",
        }
        for number in range(1, TRIES + 1):
            try:
                with _explained():
                    status, answer = self._cluster.send(
                        "PUT",
                        self._to_pod(pod, path),
                        piece,
                        headers=headers,
                        seconds=PIECE_SECONDS,
                    )
            except PlaceUnreachableError:
                status, answer = 0, b""
            if status == 200:
                return
            if status == 507:
                raise RefusedThereError(
                    "The disk in the cluster is full.",
                    next_step="Remove this copy, then send the version again.",
                )
            if number < TRIES:
                self._pause(LOOK_EVERY * number)
        raise PlaceUnreachableError(
            f"The cluster did not take a part of a file ({status or 'no answer'} "
            f"{answer[:100].decode('utf-8', 'replace')}).".replace(" )", ")")
        )

    def _digests(self, copy: Copy, pod: str, is_cancelled: Cancelled) -> dict[str, Any]:
        """The program in the pod reads every file again."""
        self._keeper(copy, pod, "POST", "/digests")
        while True:
            answer = self._keeper(copy, pod, "GET", "/digests")
            if answer["state"] == "done":
                return dict(answer["files"])
            if answer["state"] != "working":
                raise PlaceError("The files in the cluster cannot be read.")
            if is_cancelled():
                raise StoppedError
            self._pause(LOOK_EVERY)

    def _keeper(self, copy: Copy, pod: str, method: str, path: str) -> dict[str, Any]:
        for number in range(1, TRIES + 1):
            with _explained():
                status, answer = self._cluster.send(
                    method, self._to_pod(pod, path), headers={KEY_HEADER: copy.key}, seconds=60.0
                )
            if status == 200:
                return dict(json.loads(answer))
            if status < 500 or number == TRIES:
                break
            self._pause(LOOK_EVERY)  # The way to a new pod can need a moment.
        raise PlaceUnreachableError(f"The program with the files does not answer ({status}).")

    def _to_pod(self, pod: str, path: str) -> str:
        return f"{self._path(LOADER)}/{pod}:{PORT}/proxy{path}"

    # --- starting ---

    def start(self, copy: Copy, is_cancelled: Cancelled) -> None:
        server = things.server(copy, self._settings)
        copy.notes[WAY] = _digest_of_the_way(server)
        self._make(copy, SERVICE, things.service(copy))
        self._make(copy, SERVER, server)
        self._wait_for(copy, lambda: self._server_pod(copy), is_cancelled)

    def _wait_for(
        self, copy: Copy, find: Callable[[], Thing | None], is_cancelled: Cancelled
    ) -> None:
        while True:
            pod = find()
            if pod is not None and _is_ready(pod):
                copy.waits_for = None
                return
            copy.waits_for = _why_it_waits(pod)
            if is_cancelled():
                raise StoppedError
            self._pause(LOOK_EVERY)

    def _pod(self, name: str) -> Thing | None:
        with _explained():
            return self._cluster.get(f"{self._path(LOADER)}/{name}")

    def _server_pod(self, copy: Copy) -> Thing | None:
        """The newest one that is not about to end."""
        labels = {things.COPY: copy.name, things.ROLE: "server"}
        with _explained():
            found = self._cluster.list(self._path(LOADER), labels)
        alive = [pod for pod in found if "deletionTimestamp" not in pod["metadata"]]
        return max(alive, key=lambda pod: pod["metadata"]["creationTimestamp"], default=None)

    # --- questions ---

    @contextmanager
    def ask(self, copy: Copy, question: Question) -> Generator[Answer]:
        if question.operation not in QUESTIONS:
            raise RefusedThereError("This route is closed.", next_step="Ask a question instead.")
        body = {**question.body, "model": TUNED if copy.facts.is_adapter else BASE}
        path = f"{self._path(SERVICE)}/{copy.name}:{things.PORT}/proxy/{question.operation}"
        headers = {KEY_HEADER: copy.key, "Content-Type": "application/json"}
        with (
            _explained(),
            self._asking.stream(
                "POST",
                path,
                json.dumps(body).encode(),
                headers=headers,
                seconds=ANSWER_SECONDS,
            ) as reply,
        ):
            yield _Reply(reply)

    # --- comparing ---

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> Sequence[str]:
        with _explained():
            program = self._cluster.get(f"{self._path(PROGRAM)}/{copy.name}")
            server = self._cluster.get(f"{self._path(SERVER)}/{copy.name}")
        if server is None:
            return ["The model server is not in the cluster any more."]
        found = []
        wanted = things.program(copy, [])["data"]
        wanted["files.json"] = json.dumps(
            {it.name: it.sha256 for it in copy.files.values()}, sort_keys=True
        )
        if program is None or program.get("data") != wanted:
            found.append("The programs of the app in the cluster were changed.")
        if _digest_of_the_way(server) != copy.notes.get(WAY):
            found.append("The model server in the cluster starts in another way now.")
        pod = self._server_pod(copy)
        if pod is None or not _is_ready(pod):
            try:
                why = _why_it_waits(pod)
            except NotTrustedError as error:  # The check of the pod itself has found it.
                return [*found, error.detail]
            if found:
                return [*found, "No model server runs there now, so nobody has read its files."]
            raise PlaceError(
                f"No model server runs in the cluster now, so its files cannot be read. {why}",
                next_step="Look at the pods of the deployment in the cluster, then try again.",
            )
        files = self._digests(copy, pod["metadata"]["name"], is_cancelled)
        for file in copy.files.values():
            there = files.pop(file.name, None)
            if there is None:
                found.append(f"“{file.name}” is not there any more.")
            elif there["sha256"] != file.sha256:
                found.append(f"“{file.name}” was changed: its digest is another one.")
        found += [
            f"“{name}” was added there. It does not belong to this version." for name in files
        ]
        return found

    # --- removing ---

    def remove(self, copy: Copy) -> Sequence[str]:
        left = []
        volume = self._volume(copy)
        for kind in (SERVER, SERVICE, LOADER, PROGRAM, SECRET, DISK):
            if kind not in copy.things:
                continue
            name = copy.things[kind]
            try:
                self._delete(copy, kind)
            except PlaceRightsError as error:
                left.append(f"The {kind} “{name}” ({error.detail})")
                continue
            if kind == DISK and not self._until_gone(DISK, name):
                left.append(
                    f"The {kind} “{name}”. The cluster removes it when no pod uses it any more."
                )
        if DISK not in copy.things:
            copy.files.clear()
            copy.save()
        if volume and (why := self._why_it_stays(volume)):
            left.append(why)
        return left

    def _volume(self, copy: Copy) -> str | None:
        """What the cluster has given for the disk."""
        if DISK not in copy.things:
            return None
        with _explained():
            claim = self._cluster.get(f"{self._path(DISK)}/{copy.things[DISK]}")
        name = (claim or {}).get("spec", {}).get("volumeName")
        return str(name) if name else None

    def _why_it_stays(self, volume: str) -> str | None:
        """An administrator can let the cluster keep each disk that somebody gives back.
        https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reclaiming"""
        try:
            with _explained():
                found = self._cluster.get(f"/api/v1/persistentvolumes/{quote(volume)}")
        except PlaceRightsError:
            return (
                f"The volume “{volume}” with the files, if the cluster keeps volumes. The account "
                "may not look at it. Ask the administrator of the cluster."
            )
        if found is None:
            return None
        if found["spec"].get("persistentVolumeReclaimPolicy") == "Retain":
            return (
                f"The volume “{volume}” with the files. The cluster keeps it, because its rule is "
                "“Retain”. Ask the administrator to delete it."
            )
        return None

    # --- things ---

    def _path(self, kind: str) -> str:
        group = "/apis/apps/v1" if kind == SERVER else "/api/v1"
        return f"{group}/namespaces/{self._settings.namespace}/{_PLURAL[kind]}"

    def _make(self, copy: Copy, kind: str, thing: Thing) -> None:
        """It is fine when it is there already, for example after the app was closed."""
        is_new = kind not in copy.things
        copy.things[kind] = thing["metadata"]["name"]
        copy.save()  # First, so that it is never forgotten there.
        try:
            with _explained():
                self._cluster.create(self._path(kind), thing)
        except PlaceUnreachableError:
            raise
        except PlaceError:
            if is_new:
                del copy.things[kind]
                copy.save()
            raise

    def _delete(self, copy: Copy, kind: str) -> None:
        with _explained():
            self._cluster.delete(f"{self._path(kind)}/{copy.things[kind]}")
        del copy.things[kind]
        copy.save()

    def _until_gone(self, kind: str, name: str) -> bool:
        waited = 0.0
        while waited < GONE_SECONDS:
            with _explained():
                if self._cluster.get(f"{self._path(kind)}/{name}") is None:
                    return True
            self._pause(LOOK_EVERY)
            waited += LOOK_EVERY
        return False


class _Reply:
    def __init__(self, reply: ClusterReply) -> None:
        self._reply = reply
        self.status = reply.status
        self.kind = reply.headers.get("content-type", "application/json")

    def pieces(self) -> Iterator[bytes]:
        yield from self._reply.pieces()


@contextmanager
def _explained() -> Generator[None]:
    """The errors of `compute`, as errors of a place."""
    try:
        yield
    except TargetUnreachableError as error:
        raise PlaceUnreachableError(error.detail) from None
    except ClusterRightsError as error:
        raise PlaceRightsError(
            error.detail,
            next_step="Ask the administrator of the cluster to give this account the role that the "
            "page of the place shows, then try again.",
        ) from None
    except ComputeError as error:
        raise RefusedThereError(error.detail, next_step=error.next_step) from None


def _is_ready(pod: Thing) -> bool:
    states = pod.get("status", {}).get("conditions") or ()
    return any(it["type"] == "Ready" and it["status"] == "True" for it in states)


_IMAGE = {"ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull"}


def _why_it_waits(pod: Thing | None) -> str:
    """Raises RefusedThereError for what never gets better by itself."""
    if pod is None:
        return "The cluster has not made the pod yet."
    status = pod.get("status", {})
    for state in (
        *(status.get("initContainerStatuses") or ()),
        *(status.get("containerStatuses") or ()),
    ):
        name = state["name"]
        ended = state.get("lastState", {}).get("terminated") or state.get("state", {}).get(
            "terminated"
        )
        waiting = state.get("state", {}).get("waiting", {})
        if waiting.get("reason") in _IMAGE:
            raise RefusedThereError(
                f"The cluster cannot load the container: {waiting.get('message', '')[:300]}",
                next_step="Look at the name of the container in the settings of the place, and "
                "whether the cluster may load it.",
            )
        if name == "check" and ended and ended.get("exitCode") and ended.get("message"):
            raise NotTrustedError(
                "The files in the cluster are not those that the app has sent: "
                f"{ended.get('message', '')[:300]}",
                next_step="Remove this copy, then send the version again.",
            )
        if name in ("check", "vllm") and ended and state.get("restartCount", 0) >= 2:
            reason = (
                "it needed more memory than it may use"
                if (ended.get("reason") == "OOMKilled")
                else f"it ended with code {ended.get('exitCode')}"
            )
            raise RefusedThereError(
                f"The program “{name}” does not start in the cluster: {reason}.",
                next_step=f"Look at the log of the pod {pod['metadata']['name']} in the cluster.",
            )
    for it in status.get("conditions") or ():
        if it["type"] == "PodScheduled" and it["status"] == "False":
            return f"The cluster has no place for it now: {it.get('message', '')[:300]}"
    if status.get("containerStatuses") and all(
        "running" in it.get("state", {}) for it in status["containerStatuses"]
    ):
        return "The model server loads the model."
    return "The cluster starts it, and loads the container if it does not have it yet."


def _digest_of_the_way(server: Thing) -> str:
    """Of what decides which program runs, with which files. Kubernetes adds much of its own."""
    pod = server["spec"]["template"]["spec"]
    way = [
        [
            it["name"],
            it["image"],
            it.get("command"),
            it.get("args"),
            [(mount["name"], mount["mountPath"]) for mount in it.get("volumeMounts", ())],
        ]
        for it in (*pod.get("initContainers", ()), *pod["containers"])
    ] + [sorted(volume["name"] for volume in pod.get("volumes", ()))]
    return hashlib.sha256(json.dumps(way).encode()).hexdigest()
