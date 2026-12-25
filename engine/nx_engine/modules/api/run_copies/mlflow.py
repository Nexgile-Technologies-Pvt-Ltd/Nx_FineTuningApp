"""Runs to an MLflow server, over its REST API.

https://mlflow.org/docs/latest/rest-api.html. The limits are those of `mlflow/utils/validation.py` in 3.19.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from nx_engine.contracts.training import RunState

from .facts import Row, Value
from .tool import (
    Line,
    Parcel,
    Progress,
    RefusedValueError,
    Remote,
    RunGoneError,
    RunHead,
    ToolError,
    Trouble,
    own_names,
    shorter,
)

API = "api/2.0/mlflow"
RUN_ID = "nx.run_id"
LONGEST_NAME, LONGEST_VALUE = 250, 6000
OLD_VALUE = 250
"""Servers before 1.28 take no more."""
METRICS_AT_ONCE, OTHERS_AT_ONCE = 1000, 100

_STATUS = {
    RunState.QUEUED: "SCHEDULED",
    RunState.RUNNING: "RUNNING",
    RunState.PAUSED: "RUNNING",
    RunState.SUCCEEDED: "FINISHED",
    RunState.FAILED: "FAILED",
    RunState.CANCELLED: "KILLED",
}


def clean_name(name: str) -> str:
    """The name that MLflow takes: letters, digits, `_`, `-`, `.`, spaces and `/`. It takes a colon too, but
    not when the server runs on Windows."""
    name = re.sub(r"[^\w./ -]", "_", name)
    # It reads a name like a path, and refuses one that has another shape as a path.
    parts = [part.strip(" .") for part in name.split("/")]
    name = "/".join(part for part in parts if part)
    return posixpath.normpath(name)[:LONGEST_NAME].rstrip(" ./") or "_"


class MlflowTool:
    def __init__(self, line: Line, place: str) -> None:
        self._line = line
        self._place = place

    def check(self) -> None:
        self._experiment(make=False)

    # --- the run -------------------------------------------------------------------

    def open(self, head: RunHead) -> Remote:
        place = self._experiment(make=True)
        found = self._ask(
            "POST",
            "runs/search",
            {
                "experiment_ids": [place],
                "filter": f"tags.`{RUN_ID}` = '{head.run_id}'",
                "max_results": 1,
                "run_view_type": "ACTIVE_ONLY",
            },
        )
        runs = found.get("runs") or []
        if runs:
            run = runs[0]
        else:
            run = self._ask(
                "POST",
                "runs/create",
                {
                    "experiment_id": place,
                    "run_name": shorter(head.name, LONGEST_NAME),
                    "start_time": _milliseconds(head.created_at),
                    "tags": [{"key": RUN_ID, "value": head.run_id}],
                },
            )["run"]
        remote_id = str(run["info"]["run_id"])
        url = f"{self._line.address}/#/experiments/{place}/runs/{remote_id}"
        return Remote(id=remote_id, place=place, url=url)

    def _experiment(self, *, make: bool) -> str:
        answer = self._line.ask(
            "GET", f"{API}/experiments/get-by-name", query={"experiment_name": self._place}
        )
        found = self._line.read(answer)
        if answer.is_success:
            experiment = found.get("experiment")
            if not isinstance(experiment, dict) or "experiment_id" not in experiment:
                raise self._line.not_the_tool()
            if experiment.get("lifecycle_stage") == "deleted":
                raise self._deleted()
            return str(experiment["experiment_id"])
        if found.get("error_code") != "RESOURCE_DOES_NOT_EXIST":
            raise self._no(found)
        if not make:
            return ""
        made = self._line.ask("POST", f"{API}/experiments/create", body={"name": self._place})
        found = self._line.read(made)
        if made.is_success:
            return str(found["experiment_id"])
        if found.get("error_code") == "RESOURCE_ALREADY_EXISTS":
            return self._experiment(make=False)  # somebody was faster by a moment
        raise self._no(found)

    def _deleted(self) -> ToolError:
        return ToolError(
            Trouble.PLACE,
            f"Somebody deleted the experiment “{self._place}” in MLflow.",
            "Restore it there, or choose another name here.",
        )

    # --- what is new -----------------------------------------------------------------

    def send(self, remote: Remote, parcel: Parcel, progress: Progress) -> None:
        if parcel.settings is not None:
            self._send_settings(remote, parcel.settings, progress)
        if parcel.links is not None:
            self._send_words(remote, "nx", parcel.links, progress)
        self._send_rows(remote, parcel.rows, progress)
        if parcel.results is not None:
            now = parcel.ended_at or datetime.now().astimezone()
            names = self._names(parcel.results.numbers, progress)
            metrics = [
                _metric(names[name], value, now, 0)
                for name, value in parcel.results.numbers.items()
            ]
            self._log(remote, "metrics", metrics, METRICS_AT_ONCE, progress)
            self._send_words(remote, "nx.result", parcel.results.words, progress)
        if parcel.state.value != progress.state:
            self._send_state(remote, parcel, progress)

    def still_here(self, remote: Remote) -> None:
        """MLflow does not ask for it."""

    def _send_settings(
        self, remote: Remote, settings: Mapping[str, Value], progress: Progress
    ) -> None:
        names = self._names(settings, progress)
        params = []
        for name, value in settings.items():
            text = str(value).lower() if isinstance(value, bool) else str(value)
            if len(text) > LONGEST_VALUE:
                progress.note(
                    f"The setting “{name}” is cut off after {LONGEST_VALUE:,} characters, because MLflow takes "
                    "no more."
                )
            params.append({"key": names[name], "value": shorter(text, LONGEST_VALUE)})
        self._log(remote, "params", params, OTHERS_AT_ONCE, progress)

    def _send_words(
        self, remote: Remote, before: str, words: Mapping[str, str], progress: Progress
    ) -> None:
        tags = [
            {"key": f"{before}.{name}", "value": shorter(value, LONGEST_VALUE)}
            for name, value in words.items()
        ]
        self._log(remote, "tags", tags, OTHERS_AT_ONCE, progress)

    def _send_rows(self, remote: Remote, rows: Sequence[Row], progress: Progress) -> None:
        metrics = [
            _metric(name, value, row.at, row.step)
            for row in rows
            for name, value in row.values.items()
        ]
        self._log(remote, "metrics", metrics, METRICS_AT_ONCE, progress)

    def _send_state(self, remote: Remote, parcel: Parcel, progress: Progress) -> None:
        # MLflow has no word for a pause, so the tag says it.
        self._send_words(remote, "nx", {"state": parcel.state.value}, progress)
        body: dict[str, Any] = {"run_id": remote.id, "status": _STATUS[parcel.state]}
        if parcel.ended_at is not None:
            body["end_time"] = _milliseconds(parcel.ended_at)
        self._ask("POST", "runs/update", body)

    def _names(self, names: Mapping[str, object], progress: Progress) -> dict[str, str]:
        found = own_names(list(names), clean_name)
        for name, other in found.items():
            if name != other:
                progress.note(
                    f"“{name}” is called “{other}” in MLflow, because MLflow does not take every character in "
                    "a name."
                )
        return found

    # --- the calls ---------------------------------------------------------------------

    def _log(
        self, remote: Remote, what: str, items: list[dict[str, Any]], most: int, progress: Progress
    ) -> None:
        for start in range(0, len(items), most):
            self._log_part(remote, what, items[start : start + most], progress)

    def _log_part(
        self, remote: Remote, what: str, items: list[dict[str, Any]], progress: Progress
    ) -> None:
        """Send the items at once. If MLflow refuses one of them, find it, and send all others."""
        if not items:
            return
        try:
            self._ask("POST", "runs/log-batch", {"run_id": remote.id, what: items})
        except RefusedValueError as error:
            if len(items) > 1:
                middle = len(items) // 2
                self._log_part(remote, what, items[:middle], progress)
                self._log_part(remote, what, items[middle:], progress)
                return
            item = items[0]
            value = item["value"]
            if isinstance(value, str) and len(value) > OLD_VALUE:
                progress.note(
                    f"“{item['key']}” is cut off after {OLD_VALUE} characters, because this MLflow takes no more."
                )
                short = {**item, "value": shorter(value, OLD_VALUE)}
                self._log_part(remote, what, [short], progress)
                return
            progress.note(f"“{item['key']}” is not in MLflow, because it was refused: {error}")

    def _ask(self, method: str, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        answer = self._line.ask(method, f"{API}/{path}", body=body)
        found = self._line.read(answer)
        if answer.is_success:
            return found
        raise self._no(found)

    def _no(self, found: Mapping[str, Any]) -> Exception:
        match found.get("error_code"):
            case "RESOURCE_DOES_NOT_EXIST" | "INVALID_STATE":
                return RunGoneError()
            case "INVALID_PARAMETER_VALUE":
                text = self._line.words(found, "message")
                # MLflow has no code of its own for something that somebody deleted there.
                if "'active' state" in text:
                    return self._deleted() if "experiment" in text else RunGoneError()
                return RefusedValueError(text)
            case str():
                return ToolError(
                    Trouble.PLACE,
                    f"MLflow refused the runs: {self._line.words(found, 'message')}",
                    "Check the address and the name of the experiment.",
                )
            case _:
                return self._line.not_the_tool()


def _metric(name: str, value: float, at: datetime, step: int) -> dict[str, Any]:
    return {"key": name, "value": value, "timestamp": _milliseconds(at), "step": step}


def _milliseconds(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
