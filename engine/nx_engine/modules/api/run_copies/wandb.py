"""Runs to Weights & Biases, with the two calls that its own library uses.

Its library (MIT) starts a program that makes its own connections, past the check of this app. So this file
speaks the same language itself. Read in the source of wandb 0.32.0: `core/internal/gql/gql_gen.go`
(UpsertBucket), `core/internal/filestream/` (file_stream) and `core/internal/api/credentials.go`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from nx_engine.contracts.training import RunState

from .facts import Row, Value
from .tool import (
    Line,
    Parcel,
    Progress,
    Remote,
    RunGoneError,
    RunHead,
    ToolError,
    Trouble,
    own_names,
    shorter,
)

LONGEST_TITLE = 128
CANCELLED = 255
"""What the library reports for a run that somebody stopped."""

_UPSERT = """
mutation UpsertBucket($name: String, $project: String, $entity: String, $displayName: String,
                      $config: JSONString) {
  upsertBucket(input: {name: $name, modelName: $project, entityName: $entity,
                       displayName: $displayName, config: $config}) {
    bucket { id name project { name entity { name } } }
    inserted
  }
}
"""
_VIEWER = "query Viewer { viewer { id entity } }"


def clean_name(name: str) -> str:
    """Letters, digits and `_`, with `/` between the groups of its charts. It takes other names too, but then
    nobody can sort or filter by them:
    https://docs.wandb.ai/support/models/articles/why-cant-i-sort-or-filter-metrics-with-c"""
    parts = [re.sub(r"[^A-Za-z0-9_]", "_", part) for part in name.split("/") if part]
    name = "/".join(parts) or "_"
    return name if re.match(r"[A-Za-z_]", name) else f"_{name}"


class WandbTool:
    def __init__(self, line: Line, place: str) -> None:
        self._line = line
        entity, _, project = place.rpartition("/")
        self._entity, self._project = entity or None, project

    def check(self) -> None:
        found = self._graph(_VIEWER, {})
        if not found.get("viewer"):
            raise ToolError(
                Trouble.KEY,
                "Weights & Biases does not know this key.",
                "Enter a key that works. Training goes on, and the runs follow later.",
            )

    # --- the run -------------------------------------------------------------------

    def open(self, head: RunHead) -> Remote:
        # The app chooses the ID, so asking twice finds the same run.
        return self._upsert(head.run_id, displayName=shorter(head.name, LONGEST_TITLE))

    def _upsert(self, run_id: str, **more: str) -> Remote:
        found = self._graph(
            _UPSERT, {"name": run_id, "project": self._project, "entity": self._entity, **more}
        )
        try:
            bucket = found["upsertBucket"]["bucket"]
            project = bucket["project"]
            place = f"{project['entity']['name']}/{project['name']}"
            remote_id = str(bucket["name"])
        except (KeyError, TypeError):
            raise self._line.not_the_tool() from None
        url = f"{self._pages()}/{quote(place)}/runs/{quote(remote_id)}"
        return Remote(id=remote_id, place=place, url=url)

    def _pages(self) -> str:
        """The address for people. The service has two, and a server of the company has one."""
        return self._line.address.replace("://api.wandb.", "://wandb.")

    # --- what is new -----------------------------------------------------------------

    def send(self, remote: Remote, parcel: Parcel, progress: Progress) -> None:
        if parcel.settings is not None or parcel.links is not None:
            self._send_config(remote, parcel, progress)
        body: dict[str, Any] = {}
        files: dict[str, Any] = {}
        lines = self._lines(parcel.rows, progress)
        if lines:
            files["wandb-history.jsonl"] = {"offset": progress.line, "content": lines}
        if parcel.results is not None:
            names = self._names(parcel.results.numbers, progress)
            progress.last |= {names[key]: value for key, value in parcel.results.numbers.items()}
        if lines or parcel.results is not None or parcel.state.value != progress.state:
            words = {**(parcel.results.words if parcel.results else {}), "state": parcel.state}
            summary = {**progress.last, **{f"nx_{key}": value for key, value in words.items()}}
            files["wandb-summary.json"] = {"offset": 0, "content": [_json(summary)]}
        if files:
            body["files"] = files
        match parcel.state:
            case RunState.PAUSED:
                # "Not dead, more comes later". Without it the tool calls a silent run crashed.
                body["preempting"] = True
            case RunState.SUCCEEDED | RunState.FAILED | RunState.CANCELLED:
                body["complete"] = True
                body["exitcode"] = {RunState.SUCCEEDED: 0, RunState.FAILED: 1}.get(
                    parcel.state, CANCELLED
                )
        if body:
            self._stream(remote, body)
        progress.line += len(lines)

    def still_here(self, remote: Remote) -> None:
        self._stream(remote, {})

    def _send_config(self, remote: Remote, parcel: Parcel, progress: Progress) -> None:
        # This replaces what stands there, so the settings and the links always travel together.
        values: dict[str, Value] = dict(parcel.settings or {})
        values |= {f"nx_{name}": value for name, value in (parcel.links or {}).items()}
        names = self._names(values, progress)
        config = {names[name]: {"value": value} for name, value in values.items()}
        self._upsert(remote.id, config=_json(config))

    def _lines(self, rows: Sequence[Row], progress: Progress) -> list[str]:
        """One line for each step. The check at a step goes into the line of that step."""
        lines: list[dict[str, Any]] = []
        for row in rows:
            before = lines[-1] if lines else {}
            same = (before.get("stage"), before.get("step")) == (row.stage + 1, row.step)
            if not (same and before.keys().isdisjoint(row.values)):
                if row.stage != progress.stage:
                    progress.stage, progress.before_stage = row.stage, progress.next_step - 1
                # The steps of this tool only go up. In a run with one stage they are those of the app.
                step = max(progress.next_step, progress.before_stage + row.step)
                progress.next_step = step + 1
                lines.append(
                    {
                        "_step": step,
                        "_timestamp": row.at.timestamp(),
                        "_runtime": row.elapsed_s,
                        "stage": row.stage + 1,
                        "step": row.step,
                    }
                )
            lines[-1].update(row.values)
            progress.last |= row.values
        return [_json(line) for line in lines]

    def _names(self, names: Mapping[str, object], progress: Progress) -> dict[str, str]:
        found = own_names(list(names), clean_name)
        for name, other in found.items():
            if name != other:
                progress.note(
                    f"“{name}” is called “{other}” in Weights & Biases, because it can only sort and filter by "
                    "names of letters, digits and “_”."
                )
        return found

    # --- the calls ---------------------------------------------------------------------

    def _stream(self, remote: Remote, body: Mapping[str, Any]) -> None:
        answer = self._line.ask(
            "POST", f"files/{quote(remote.place)}/{quote(remote.id)}/file_stream", body=body
        )
        if answer.status_code == 404:
            raise RunGoneError
        if not answer.is_success:
            raise ToolError(
                Trouble.PLACE,
                f"Weights & Biases refused a part of a run (status {answer.status_code}).",
                "The app tries again by itself. If this stays, look at the run there.",
            )

    def _graph(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        answer = self._line.ask("POST", "graphql", body={"query": query, "variables": variables})
        found = self._line.read(answer)
        errors = found.get("errors")
        if errors:
            first = errors[0] if isinstance(errors, list) and isinstance(errors[0], dict) else {}
            raise ToolError(
                Trouble.PLACE,
                f"Weights & Biases refused this: {self._line.words(first, 'message') or 'no reason given'}",
                "Check the name of the team and the project, and whether your key may write there.",
            )
        data = found.get("data")
        if not isinstance(data, dict):
            raise self._line.not_the_tool()
        return data


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)
