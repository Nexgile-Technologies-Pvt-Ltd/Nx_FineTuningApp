"""Stand-ins for MLflow and Weights & Biases, on this computer.

The stand-in for MLflow knows the calls that the app makes, and refuses what MLflow 3.19 refuses. The same tests
run with a real one when `NX_MLFLOW` names its program, so that nobody has to believe the stand-in.
The answers of the one for Weights & Biases are written after the source of its library, version 0.32.0:
nobody has given us an account.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

type Answer = tuple[int, dict[str, Any]]


class RunTool:
    """What both have in common: they can be away, and they can ask for a key."""

    authorization: str | None = None

    def __init__(self) -> None:
        self.address = ""
        self.down = False
        self.lose_answers = 0
        """How many of the next requests are done, while their answer gets lost."""
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def answer(self, path: str, query: dict[str, str], body: dict[str, Any]) -> Answer:
        raise NotImplementedError

    @property
    def everything(self) -> str:
        """All that ever arrived, as one text."""
        return json.dumps(self.requests, ensure_ascii=False)

    @contextmanager
    def running(self) -> Iterator[RunTool]:
        tool = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self._do({})

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", 0))
                self._do(json.loads(self.rfile.read(length) or b"{}"))

            def _do(self, body: dict[str, Any]) -> None:
                parts = urlsplit(self.path)
                found: dict[str, Any] = {}
                query = {name: values[0] for name, values in parse_qs(parts.query).items()}
                if tool.down:
                    status = 503
                elif tool.authorization not in (None, self.headers.get("authorization")):
                    status = 401
                else:
                    tool.requests.append((parts.path, body))
                    status, found = tool.answer(parts.path, query, body)
                if tool.lose_answers:
                    tool.lose_answers -= 1
                    self.close_connection = True
                    return
                data = json.dumps(found).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.address = f"http://127.0.0.1:{server.server_port}"
        try:
            yield self
        finally:
            server.shutdown()
            server.server_close()


def bearer(key: str) -> str:
    return f"Bearer {key}"


def basic(name: str, key: str) -> str:
    return "Basic " + base64.b64encode(f"{name}:{key}".encode()).decode()


class MlflowStandIn(RunTool):
    def __init__(self, *, longest_value: int = 6000) -> None:
        super().__init__()
        self.longest_value = longest_value
        self.experiments: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, dict[str, Any]] = {}

    def answer(self, path: str, query: dict[str, str], body: dict[str, Any]) -> Answer:
        do: dict[str, Callable[[], Answer]] = {
            "experiments/get-by-name": lambda: self._experiment(query["experiment_name"]),
            "experiments/create": lambda: self._new_experiment(body["name"]),
            "runs/search": lambda: self._search(body),
            "runs/create": lambda: self._create(body),
            "runs/log-batch": lambda: self._log(body),
            "runs/update": lambda: self._update(body),
            "runs/delete": lambda: self._delete(body["run_id"]),
            "runs/get": lambda: self._get(query["run_id"]),
            "metrics/get-history": lambda: self._history(query["run_id"], query["metric_key"]),
        }
        return do[path.removeprefix("/api/2.0/mlflow/")]()

    def _experiment(self, name: str) -> Answer:
        found = [it for it in self.experiments.values() if it["name"] == name]
        if not found:
            return _no(
                "RESOURCE_DOES_NOT_EXIST", f"Could not find experiment with name '{name}'", 404
            )
        return 200, {"experiment": found[0]}

    def _new_experiment(self, name: str) -> Answer:
        number = str(len(self.experiments) + 1)
        self.experiments[number] = {
            "experiment_id": number,
            "name": name,
            "lifecycle_stage": "active",
        }
        return 200, {"experiment_id": number}

    def _search(self, body: dict[str, Any]) -> Answer:
        wanted = re.fullmatch(r"tags\.`(.+)` = '(.+)'", body["filter"])
        assert wanted
        return 200, {
            "runs": [
                {"info": {"run_id": run_id}}
                for run_id, run in self.runs.items()
                if run["experiment_id"] in body["experiment_ids"]
                and run["tags"].get(wanted[1]) == wanted[2]
                and not run["deleted"]
            ]
        }

    def _create(self, body: dict[str, Any]) -> Answer:
        run_id = f"{len(self.runs) + 1:032x}"
        self.runs[run_id] = {
            "experiment_id": body["experiment_id"],
            "name": body["run_name"],
            "status": "RUNNING",
            "tags": {tag["key"]: tag["value"] for tag in body["tags"]},
            "params": {},
            "metrics": {},
            "deleted": False,
        }
        return 200, {"run": {"info": {"run_id": run_id}}}

    def _log(self, body: dict[str, Any]) -> Answer:
        run = self.runs[body["run_id"]]
        if run["deleted"]:
            text = (
                f"The run {body['run_id']} must be in the 'active' state. Current state is deleted."
            )
            return _no("INVALID_PARAMETER_VALUE", text)
        metrics, params, tags = (body.get(name, []) for name in ("metrics", "params", "tags"))
        assert len(metrics) <= 1000
        assert len(params) <= 100
        assert len(tags) <= 100
        for item in [*metrics, *params, *tags]:
            key = item["key"]
            if (
                not re.fullmatch(r"[/\w.\- ]*", key)
                or posixpath.normpath(key) != key
                or len(key) > 250
            ):
                return _no("INVALID_PARAMETER_VALUE", f"Invalid value {key!r} for parameter 'key'")
        for item in [*params, *tags]:
            if len(item["value"]) > self.longest_value:
                return _no("INVALID_PARAMETER_VALUE", f"'{item['key']}' exceeds the maximum length")
        for item in params:
            if run["params"].setdefault(item["key"], item["value"]) != item["value"]:
                return _no("INVALID_PARAMETER_VALUE", "Changing param values is not allowed.")
        run["tags"] |= {tag["key"]: tag["value"] for tag in tags}
        for item in metrics:
            point = (item["step"], item["timestamp"], item["value"])
            points = run["metrics"].setdefault(item["key"], [])
            if point not in points:  # its table has a unique key
                points.append(point)
        return 200, {}

    def _update(self, body: dict[str, Any]) -> Answer:
        self.runs[body["run_id"]]["status"] = body["status"]
        return 200, {}

    def _delete(self, run_id: str) -> Answer:
        self.runs[run_id]["deleted"] = True
        return 200, {}

    def _get(self, run_id: str) -> Answer:
        run = self.runs[run_id]
        data = {
            name: [{"key": key, "value": value} for key, value in run[name].items()]
            for name in ("tags", "params")
        }
        data["metrics"] = [
            {"key": key, "value": max(points)[2]} for key, points in run["metrics"].items()
        ]
        return 200, {
            "run": {"info": {"status": run["status"], "run_name": run["name"]}, "data": data}
        }

    def _history(self, run_id: str, name: str) -> Answer:
        points = self.runs[run_id]["metrics"].get(name, [])
        return 200, {
            "metrics": [
                {"step": step, "timestamp": at, "value": value} for step, at, value in points
            ]
        }


def _no(code: str, message: str, status: int = 400) -> Answer:
    return status, {"error_code": code, "message": message}


class WandbStandIn(RunTool):
    """Keeps the lines of each run, and writes over a line that comes twice."""

    def __init__(self) -> None:
        super().__init__()
        self.runs: dict[str, dict[str, Any]] = {}

    def answer(self, path: str, query: dict[str, str], body: dict[str, Any]) -> Answer:
        if path == "/graphql":
            if "viewer" in body["query"]:
                return 200, {"data": {"viewer": {"id": "VXNlcjox", "entity": "data-team"}}}
            return self._upsert(body["variables"])
        found = re.fullmatch(r"/files/([^/]+)/([^/]+)/([^/]+)/file_stream", path)
        assert found
        run = self.runs.get(found[3])
        if run is None:
            return 404, {"error": "run not found"}
        for name, change in body.get("files", {}).items():
            lines = run["files"].setdefault(name, [])
            assert change["offset"] <= len(lines), "a hole in the file"
            lines[change["offset"] : change["offset"] + len(change["content"])] = [
                json.loads(line) for line in change["content"]
            ]
        run["streams"] += 1
        run["state"] = {0: "finished", None: run["state"]}.get(body.get("exitcode"), "failed")
        if body.get("preempting"):
            run["state"] = "preempting"
        elif not body.get("complete"):
            run["state"] = "running"
        return 200, {"exitcode": None, "limits": {}}

    def _upsert(self, wanted: dict[str, Any]) -> Answer:
        entity, project = wanted["entity"] or "data-team", wanted["project"]
        if entity != "data-team":
            message = f"entity {entity} not found during upsertBucket"
            return 200, {"errors": [{"message": message, "path": ["upsertBucket"]}], "data": None}
        inserted = wanted["name"] not in self.runs
        run = self.runs.setdefault(
            wanted["name"], {"files": {}, "config": {}, "state": "running", "streams": 0}
        )
        if "displayName" in wanted:
            run["name"] = wanted["displayName"]
        if "config" in wanted:
            run["config"] = json.loads(wanted["config"])
        bucket = {
            "id": "UnVuOjE=",
            "name": wanted["name"],
            "project": {"name": project, "entity": {"name": entity}},
        }
        return 200, {"data": {"upsertBucket": {"bucket": bucket, "inserted": inserted}}}
