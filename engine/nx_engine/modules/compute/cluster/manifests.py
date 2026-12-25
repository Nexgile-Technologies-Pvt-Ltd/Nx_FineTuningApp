"""The job of one run. It is suspended when it is made, and Kueue starts it.

The pod needs no rights in Kubernetes and none in the cluster's network except the way to this
app. It has a disk of its own that goes with it, so everything worth keeping comes back here.
"""

from __future__ import annotations

import re
from pathlib import Path

from nx_engine.contracts.compute import RunPriority
from nx_engine.modules.compute.cluster.kube import Thing
from nx_engine.modules.compute.cluster.queues import (
    OWNER_LABEL,
    PRIORITY_LABEL,
    QUEUE_LABEL,
    Names,
)
from nx_engine.modules.compute.cluster.settings import ClusterSettings

RUN_LABEL = "nx-finetuning/run"
START_NOTE = "nx-finetuning/start"
"""Which start of the run this job belongs to. After “resume” it is another one."""
EARLIER_NOTE = "nx-finetuning/interruptions-before"
"""How often the run was interrupted in its earlier jobs."""
FOLDER = "/work"
USER = 10001
"""The user of the image of the team server."""
AGENT = Path(__file__).with_name("agent.py")
_SHARED_MEMORY = "2Gi"
"""PyTorch loads rows in more than one process and passes them on through /dev/shm. The usual
64 MB are too few (https://docs.pytorch.org/docs/stable/notes/multiprocessing.html)."""


def job_name(run_id: str) -> str:
    return "nx-run-" + re.sub(r"[^a-z0-9]+", "-", run_id.lower()).strip("-")[-50:]


def secret(run_id: str, token: str, job: Thing) -> Thing:
    """The token of the pod. It goes with the job."""
    name = job["metadata"]["name"]
    owner = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "name": name,
        "uid": job["metadata"]["uid"],
    }
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "ownerReferences": [owner]},
        "stringData": {"token": token},
    }


def job(
    settings: ClusterSettings,
    *,
    run_id: str,
    start: str,
    unit: str,
    priority: RunPriority,
    interruptions: int,
    certificate: str,
    gpus: int = 1,
) -> Thing:
    """The training software uses one GPU. `gpus` is for tests of the queue."""
    names = Names(settings)
    labels = {OWNER_LABEL: names.cohort, RUN_LABEL: run_id}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": job_name(run_id),
            "labels": labels
            | {
                QUEUE_LABEL: names.queue(unit),
                PRIORITY_LABEL: names.priority(priority.value),
            },
            "annotations": {START_NOTE: start, EARLIER_NOTE: str(interruptions)},
        },
        "spec": {
            "suspend": True,
            "completions": 1,
            "parallelism": 1,
            # The app decides when a run has failed. Kubernetes only replaces pods.
            "backoffLimit": 1_000_000,
            "template": {
                "metadata": {"labels": labels},
                "spec": _pod(settings, run_id, certificate, gpus),
            },
        },
    }


def _pod(settings: ClusterSettings, run_id: str, certificate: str, gpus: int) -> Thing:
    lost = [
        {
            "key": f"node.kubernetes.io/{state}",
            "operator": "Exists",
            "effect": "NoExecute",
            "tolerationSeconds": settings.seconds_until_lost,
        }
        for state in ("unreachable", "not-ready")
    ]
    pod: Thing = {
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": settings.seconds_to_save,
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "nodeSelector": dict(settings.node_selector),
        "tolerations": [dict(one) for one in settings.tolerations] + lost,
        # The levels “restricted” of the Pod Security Standards asks for this.
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": USER,
            "runAsGroup": USER,
            "fsGroup": USER,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [_container(settings, run_id, certificate, gpus)],
        "volumes": [
            {"name": "work", "emptyDir": {"sizeLimit": settings.disk}},
            {"name": "tmp", "emptyDir": {}},
            {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": _SHARED_MEMORY}},
        ],
    }
    if settings.pull_secrets:
        pod["imagePullSecrets"] = [{"name": name} for name in settings.pull_secrets]
    if settings.runtime_class:
        pod["runtimeClassName"] = settings.runtime_class
    return pod


def _container(settings: ClusterSettings, run_id: str, certificate: str, gpus: int) -> Thing:
    token = {"secretKeyRef": {"name": job_name(run_id), "key": "token"}}
    return {
        "name": "run",
        "image": settings.image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "-I", "-u", "-c", AGENT.read_text(encoding="utf-8")],
        "env": [
            {"name": "NX_ENGINE", "value": settings.engine},
            {"name": "NX_CERTIFICATE", "value": certificate},
            {"name": "NX_RUN", "value": run_id},
            {"name": "NX_FOLDER", "value": FOLDER},
            {"name": "NX_POD", "valueFrom": {"fieldRef": {"fieldPath": "metadata.uid"}}},
            {"name": "NX_TOKEN", "valueFrom": token},
            {"name": "HOME", "value": FOLDER},
        ],
        "resources": {
            "requests": {"cpu": settings.cpu, "memory": settings.memory},
            "limits": {"memory": settings.memory, settings.gpu_resource: str(gpus)},
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "volumeMounts": [
            {"name": "work", "mountPath": FOLDER},
            {"name": "tmp", "mountPath": "/tmp"},  # noqa: S108 - a volume of the pod
            {"name": "shm", "mountPath": "/dev/shm"},  # noqa: S108
        ],
    }
