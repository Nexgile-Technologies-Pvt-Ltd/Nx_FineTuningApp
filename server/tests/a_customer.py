"""What people do in the closed network with the SDK. `test_closed_network.py` starts it on the desk there.

    python3 a_customer.py train <file with examples> <model>    from a file to an agent that gets answers
    python3 a_customer.py ask                                   the same agent asks once more

The model of the bundle is tiny and has random weights. So its tests end with "Not ready", and a person has to take
the responsibility for its release. That says nothing about the quality of a real model.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from nx_finetuning import Client
from nx_finetuning.client import DecisionNeeded

OWNER = "Sample Owner"
WHY = "A made-up model for a test"
AGENT = Path("agent.json")


def train(nx: Client, file: str, model: str) -> dict[str, Any]:
    """Go the whole way, and return what a test wants to know about it."""
    project = nx.projects.create("SAMPLE Closed network", owner=OWNER)
    line = nx.lines.create(project["id"], "Claims", task="Say which kind it is", owner=OWNER)
    shares = {"train": 65, "validation": 10, "test": 25}
    dataset = nx.datasets.from_file(
        line["id"], file, written_by="people", licence="own", shares=shares
    )
    _overrule_the_fit_check(nx, line["id"])

    def with_decisions[T](step: Callable[[], T]) -> T:
        """Whoever may decide says yes, as often as the app asks."""
        while True:
            try:
                return step()
            except DecisionNeeded:
                if not (asked := list(nx.decisions.list(project["id"]))):
                    raise
                for one in asked:
                    nx.decisions.decide(nx.decisions.get(one["id"]), approve=True, reason=WHY)

    # The app suggests larger models, which this computer cannot train. So a person names this one.
    choices = with_decisions(
        lambda: nx.training.choices(line["id"], dataset["id"], model_id=model, name="Tiny")
    )
    [run] = with_decisions(lambda: nx.training.start(choices))
    trained = nx.training.wait(run["id"])
    # The registry makes the version from the files of the run, and that takes some seconds more.
    path = f"/training/runs/{run['id']}"
    version_id = nx.wait(path, until=lambda now: bool(now["version_id"]))["version_id"]
    gate = with_decisions(lambda: nx.tests.run(version_id, dataset["id"], compare_with=model))
    runs = nx.call("GET", "/evaluation/runs", line_id=line["id"], version_id=version_id)["items"]
    _release(nx, version_id)
    _serve(nx, line["id"], version_id)
    _let_an_agent_in(nx, project["id"], line["id"])
    return {
        "run": trained["state"],
        "reason": trained["reason"],
        "tests": {it["test_set_name"]: it["run"]["state"] for it in runs},
        "gate": gate["gate"]["status"],
        "answer": ask(),
    }


def _overrule_the_fit_check(nx: Client, line_id: str) -> None:
    asked = ("narrowness", "facts", "form", "citation", "per_person", "rules")
    answers = dict.fromkeys(asked, "unknown")
    nx.call("POST", "/fit/verdicts", body={"line_id": line_id, "answers": answers})
    ends_on = (datetime.now(UTC) + timedelta(days=7)).date()
    more = {"approver": OWNER, "kind": "other", "reason": WHY, "ends_on": str(ends_on)}
    nx.call("POST", "/fit/overrides", body={"line_id": line_id, **more})


def _release(nx: Client, version_id: str) -> None:
    gate = nx.versions.ask_for_release(version_id)
    ends_at = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    body = {
        "seen": gate["seen"],
        "approve": True,
        "reason": WHY,
        "override": {"approver_name": OWNER, "ends_at": ends_at},
    }
    nx.call("POST", f"/registry/gates/{gate['id']}/decision", body=body)


def _serve(nx: Client, line_id: str, version_id: str) -> None:
    body = {"version_id": version_id, "reason": WHY}
    nx.call("POST", f"/serving/lines/{line_id}/switch", body=body)
    until = time.monotonic() + 300
    while time.monotonic() < until:
        found = nx.call("GET", f"/serving/lines/{line_id}")
        if found["last_switch"]["state"] == "failed":
            raise SystemExit(f"{found['last_switch']}")
        if found["live"] and found["live"]["state"] == "ready":
            return
        time.sleep(1)
    raise SystemExit(f"The version never answered: {found}")


def _let_an_agent_in(nx: Client, project_id: str, line_id: str) -> None:
    body = {"name": "Claims agent", "project_id": project_id, "model": f"line:{line_id}"}
    agent = nx.call("POST", "/router/agents", body=body)["agent"]
    key = nx.call("POST", f"/router/agents/{agent['id']}/keys", body={})["key"]
    content = {"address": agent["address"], "key": key, "model": f"line:{line_id}"}
    AGENT.write_text(json.dumps(content), encoding="utf-8")


def ask() -> dict[str, Any]:
    """Ask the model line through the gateway, as an agent does."""
    agent = json.loads(AGENT.read_text(encoding="utf-8"))
    question = "SAMPLE claim 1: one train ride in Beton for 49 euros. Which kind is it?"
    body = {
        "model": agent["model"],
        "messages": [{"role": "user", "content": question}],
        "max_tokens": 12,
    }
    head = {"Authorization": f"Bearer {agent['key']}", "Content-Type": "application/json"}
    address = f"{agent['address']}/chat/completions"
    request = urllib.request.Request(address, json.dumps(body).encode(), head)
    with urllib.request.urlopen(request, timeout=60) as answer:
        found: dict[str, Any] = json.loads(answer.read())
    return found


if __name__ == "__main__":
    if sys.argv[1] == "ask":
        result = ask()
    else:
        result = train(Client(say=lambda text: print(text, file=sys.stderr)), *sys.argv[2:])
    print(json.dumps(result))
