"""What one copy needs in a Kubernetes cluster.

Everything has the name of the copy and lies in one namespace, so it can be found and removed. The
pods get no account of the cluster. They fit the level "restricted" of the Pod Security Standards
(https://kubernetes.io/docs/concepts/security/pod-security-standards/).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from nx_engine.modules.serving.outside import keeper_there
from nx_engine.modules.serving.outside.base import Copy, PackageFile
from nx_engine.modules.serving.outside.settings import KubernetesSettings
from nx_engine.modules.serving.outside.vllm_there import CLOSED, arguments
from nx_engine.modules.serving.tools import serve_vllm

type Thing = dict[str, Any]

MANAGED = "app.kubernetes.io/managed-by"
COPY = "nx-finetuning/copy"
VERSION = "nx-finetuning/version"
ROLE = "nx-finetuning/part"
FILES, PROGRAM, PORT = "/files", "/program", 8000
USER = 10001
GB = 1024**3
_KEEPER = Path(keeper_there.__file__)
_SERVER = Path(serve_vllm.__file__)


def _head(copy: Copy, name: str | None = None) -> Thing:
    labels = {MANAGED: "nx-finetuning", COPY: copy.name, VERSION: copy.version_id}
    return {"name": name or copy.name, "labels": labels}


def secret(copy: Copy) -> Thing:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _head(copy),
        "stringData": {"key": copy.key},
    }


def program(copy: Copy, files: Iterable[PackageFile]) -> Thing:
    """Our two programs, and the list of the files with their digests."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _head(copy),
        "data": {
            _KEEPER.name: _KEEPER.read_text(encoding="utf-8"),
            _SERVER.name: _SERVER.read_text(encoding="utf-8"),
            "files.json": json.dumps({it.name: it.sha256 for it in files}, sort_keys=True),
        },
    }


def disk(copy: Copy, settings: KubernetesSettings, size: int) -> Thing:
    spec: Thing = {
        "accessModes": ["ReadWriteOnce"],
        # The file system needs some space for itself.
        "resources": {"requests": {"storage": f"{math.ceil(size * 1.06 / GB) + 1}Gi"}},
    }
    if settings.storage_class:
        spec["storageClassName"] = settings.storage_class
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": _head(copy),
        "spec": spec,
    }


def loader_name(copy: Copy) -> str:
    return f"{copy.name}-loader"


def loader(copy: Copy, settings: KubernetesSettings) -> Thing:
    """A pod that takes the files. It goes when all have arrived."""
    head = _head(copy, loader_name(copy))
    head["labels"][ROLE] = "loader"
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": head,
        "spec": {
            **_pod(copy, settings),
            "restartPolicy": "Always",
            "containers": [_keeper(copy, settings, "take")],
        },
    }


def server(copy: Copy, settings: KubernetesSettings) -> Thing:
    head = _head(copy)
    labels = {**head["labels"], ROLE: "server"}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": head,
        "spec": {
            "replicas": 1,
            # Two at once would need the GPU and the disk twice.
            "strategy": {"type": "Recreate"},
            "selector": {"matchLabels": {COPY: copy.name, ROLE: "server"}},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    **_pod(copy, settings),
                    "initContainers": [_keeper(copy, settings, "check")],
                    "containers": [_vllm(copy, settings), _keeper(copy, settings, "show")],
                },
            },
        },
    }


def service(copy: Copy) -> Thing:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _head(copy),
        "spec": {
            "type": "ClusterIP",
            "selector": {COPY: copy.name, ROLE: "server"},
            "ports": [{"name": "http", "port": PORT, "targetPort": PORT}],
        },
    }


def _pod(copy: Copy, settings: KubernetesSettings) -> Thing:
    return {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "nodeSelector": dict(settings.node_labels),
        "tolerations": [
            # The usual mark of computers that are only for work with a GPU.
            {"key": settings.gpu_resource, "operator": "Exists", "effect": "NoSchedule"}
        ],
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": USER,
            "runAsGroup": USER,
            "fsGroup": USER,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumes": [
            {"name": "files", "persistentVolumeClaim": {"claimName": copy.name}},
            {"name": "program", "configMap": {"name": copy.name}},
            {"name": "tmp", "emptyDir": {}},
            {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "2Gi"}},
        ],
    }


_LOCKED = {
    "allowPrivilegeEscalation": False,
    "readOnlyRootFilesystem": True,
    "capabilities": {"drop": ["ALL"]},
}


def _keeper(copy: Copy, settings: KubernetesSettings, way: str) -> Thing:
    found: Thing = {
        "name": {"take": "loader", "check": "check", "show": "files"}[way],
        "image": settings.image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "-I", f"{PROGRAM}/{_KEEPER.name}", way],
        "env": _environment({"NX_FILES": FILES, "NX_LIST": f"{PROGRAM}/files.json"}),
        "resources": {
            "requests": {"cpu": "100m", "memory": "128Mi"},
            "limits": {"memory": "512Mi"},
        },
        "securityContext": _LOCKED,
        "volumeMounts": [
            {"name": "files", "mountPath": FILES, "readOnly": way != "take"},
            {"name": "program", "mountPath": PROGRAM, "readOnly": True},
        ],
    }
    if way != "check":
        found["env"].append(_key(copy, "NX_KEY"))
        found["ports"] = [{"containerPort": keeper_there.PORT}]
        found["readinessProbe"] = {
            "httpGet": {"path": "/ready", "port": keeper_there.PORT},
            "periodSeconds": 2,
        }
    return found


def _vllm(copy: Copy, settings: KubernetesSettings) -> Thing:
    home = "/tmp"  # noqa: S108 - a volume of the pod
    return {
        "name": "vllm",
        "image": settings.image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "-I", f"{PROGRAM}/{_SERVER.name}"],
        "args": arguments(copy.facts, FILES, port=PORT, gpus=settings.gpus),
        "env": [
            *_environment(
                {
                    **CLOSED,
                    "HOME": home,
                    "HF_HOME": home,
                    "VLLM_CACHE_ROOT": home,
                    "VLLM_CONFIG_ROOT": home,
                }
            ),
            _key(copy, serve_vllm.KEY),
        ],
        "ports": [{"containerPort": PORT}],
        "resources": {
            "requests": {"cpu": "1", "memory": settings.memory},
            "limits": {"memory": settings.memory, settings.gpu_resource: str(settings.gpus)},
        },
        # Loading takes minutes. After that, a server that does not answer is started again.
        "startupProbe": {
            "httpGet": {"path": "/health", "port": PORT},
            "periodSeconds": 5,
            "failureThreshold": 720,
        },
        "readinessProbe": {"httpGet": {"path": "/health", "port": PORT}, "periodSeconds": 5},
        "livenessProbe": {
            "httpGet": {"path": "/health", "port": PORT},
            "periodSeconds": 20,
            "failureThreshold": 6,
        },
        "securityContext": _LOCKED,
        "volumeMounts": [
            {"name": "files", "mountPath": FILES, "readOnly": True},
            {"name": "program", "mountPath": PROGRAM, "readOnly": True},
            {"name": "tmp", "mountPath": home},
            {"name": "shm", "mountPath": "/dev/shm"},  # noqa: S108
        ],
    }


def _environment(values: Mapping[str, str]) -> list[Thing]:
    return [{"name": name, "value": value} for name, value in values.items()]


def _key(copy: Copy, name: str) -> Thing:
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": copy.name, "key": "key"}}}
