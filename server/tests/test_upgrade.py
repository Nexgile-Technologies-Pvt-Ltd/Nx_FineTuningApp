"""Upgrades the server and goes back again, while made-up agents ask one question after the other (#33).

It runs in the same cluster as `test_cluster.py`.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from .cluster import IMAGE, Installation, Site, eventually

pytestmark = [
    pytest.mark.skipif(os.environ.get("NX_TEST_CLUSTER") != "1", reason="NX_TEST_CLUSTER is not 1"),
    pytest.mark.slow,
    pytest.mark.timeout(900),
]

LONG = 12
"""Seconds of a long answer. A gateway that stops takes no new questions after five."""


@pytest.fixture
def customer(site: Site) -> Iterator[Callable[..., None]]:
    """Starts made-up programs of the customer, outside of the installation."""
    script = (Path(__file__).parent / "traffic.py").read_text(encoding="utf-8")
    names: list[str] = []

    def start(name: str, *arguments: str) -> None:
        names.append(name)
        container = {
            "name": name,
            "image": f"{IMAGE}:dev",
            "imagePullPolicy": "Never",
            "command": ["python", "-I", "/script/traffic.py", *arguments],
            "volumeMounts": [
                {"name": "script", "mountPath": "/script"},
                {"name": "certs", "mountPath": "/certs"},
            ],
        }
        site.cluster.apply(
            site.NAMESPACE,
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "traffic"},
                "data": {"traffic.py": script},
            },
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {"name": name, "labels": {"app": name}},
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [container],
                    "volumes": [
                        {"name": "script", "configMap": {"name": "traffic"}},
                        {"name": "certs", "secret": {"secretName": "certs"}},
                    ],
                },
            },
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": name},
                "spec": {"selector": {"app": name}, "ports": [{"port": 9000}]},
            },
        )
        ready = ("wait", "--for=condition=Ready", "--timeout=60s", f"pod/{name}")
        site.cluster.kubectl("-n", site.NAMESPACE, *ready)

    yield start
    for name in names:
        site.cluster.kubectl("-n", site.NAMESPACE, "delete", "pod,service", name, "--now")


def results(site: Site) -> Any:
    """Tell the agents to stop, and return what they counted."""
    kubectl = site.cluster.kubectl
    kubectl("-n", site.NAMESPACE, "exec", "agents", "--", "touch", "/tmp/stop")
    done = ("wait", "--for=jsonpath={.status.phase}=Succeeded", "--timeout=90s", "pod/agents")
    kubectl("-n", site.NAMESPACE, *done)
    return json.loads(kubectl("-n", site.NAMESPACE, "logs", "agents"))


def gateways(nx: Installation) -> list[str]:
    """The pods that answer agents, or still end their answers."""
    label = ("-l", "app.kubernetes.io/component=gateway", "-o", "name")
    return nx.account.kubectl("-n", nx.namespace, "get", "pod", *label).split()


def test_agents_notice_neither_an_upgrade_nor_the_way_back(
    new: Callable[..., Installation], site: Site, customer: Callable[..., None]
) -> None:
    nx = new()
    # Both are still switched off in `module.toml`.
    settings = (
        "gateway.drainSeconds=60",
        "env[0].name=NX_ENABLE_MODULES",
        r"env[0].value=router\,serving",
    )
    nx.install(*settings)
    customer("model", "model")

    def call(path: str, **body: Any) -> Any:
        status, answer = nx.call(f"/api/v1{path}", body)
        assert status in (200, 201, 204), answer
        return answer

    where = {"purpose": "model_call", "host": site.MODEL, "port": 9000, "internal": True}
    call("/security/allowed-addresses", **where)
    names = {"name": "Made-up claims", "business_unit": "Made up", "owner_name": "Zoë"}
    project = call("/projects", **names)
    model = {"name": "Made up", "kind": "open", "model_id": "granite-4.2-8b"}
    served = {"base_url": f"https://{site.MODEL}:9000/v1", "upstream_model": "made-up"}
    target = call("/router/targets", **model, **served)["target"]
    its = {"name": "Claims", "project_id": project["id"], "model": target["id"]}
    agent = call("/router/agents", **its)["agent"]
    key = call(f"/router/agents/{agent['id']}/keys", name="Made up")["key"]

    customer("agents", "agents", agent["address"], key, str(LONG))
    time.sleep(LONG)
    nx.install(*settings, "image.tag=next")
    eventually(lambda: gateways(nx), lambda it: len(it) == 1)
    time.sleep(LONG)
    nx.helm("rollback", nx.name, "1", "--wait", "--timeout", "150s")
    eventually(lambda: gateways(nx), lambda it: len(it) == 1)
    time.sleep(LONG)
    found = results(site)

    print(json.dumps(found))
    gaps = "SELECT id, position, until, lost, reason FROM router_log_gaps"
    print(nx.site.sql(gaps, nx.database))
    assert found["lost"] == []
    assert found["done"]["short"] > 1000
    assert found["done"]["long"] > 30
    # The old version works on the tables of the new one, and each request is in the log once, without a gap.
    assert nx.site.sql("SELECT count(*) FROM hello_next", nx.database) == "0"
    assert nx.call("/health/ready")[0] == 200
    count = "SELECT count(*), count(DISTINCT id), min(result), max(result) FROM router_decisions"
    each = found["done"]["short"] + found["done"]["long"]
    said = f"{each}|{each}|answered|answered"
    eventually(lambda: nx.site.sql(count, nx.database), lambda it: it == said)
    assert nx.site.sql("SELECT count(*) FROM router_log_gaps", nx.database) == "0"
    month = nx.call("/api/v1/core/server/availability")[1]
    assert (month["router"]["answered"], month["router"]["availability"]) == (str(each), 1.0)
