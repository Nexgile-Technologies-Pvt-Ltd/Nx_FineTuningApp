"""Asks for every main list as the screens do, and says how long the slow ones took."""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from .fill import Filled

TARGET = 2.0
"""Seconds at p95 (#34, proposed)."""
PAGES = 5


@dataclass(frozen=True, slots=True)
class Question:
    """One list, with the filters that a person can set."""

    name: str
    path: str
    filters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Took:
    """The times of one list, in seconds."""

    name: str
    median: float
    p95: float
    slowest: float
    problem: str = ""


def questions(place: Filled) -> Iterator[Question]:
    """The main lists of the app: one screen each, plus the filters that look at the most rows."""
    project, line, version = place.project, place.line, place.version
    in_project = {"project_id": project}
    yield Question("Projects", "/projects", {})
    yield Question("Home: model lines", "/projects/home/lines", {})
    yield Question("Home: value", "/projects/home/value", {"period": "month"})
    yield Question("Lines of a project", f"/projects/{project}/lines", {})
    yield Question("Runs of a line", f"/projects/lines/{line}/runs", {})
    yield Question("Sources", "/sources/connections", in_project)
    yield Question("Documents", "/sources/documents", in_project)
    yield Question(
        "Documents: find a name", "/sources/documents", {**in_project, "name_contains": "0499"}
    )
    yield Question(
        "Documents: one folder", "/sources/documents", {**in_project, "folder": "claims"}
    )
    yield Question("Documents to look at", "/sources/review/documents", in_project)
    yield Question("Personal data: documents", "/curation/privacy/documents", in_project)
    yield Question("Personal data: overview", "/curation/privacy/summary", in_project)
    yield Question("Categories: documents", "/curation/assignments", in_project)
    yield Question("Duplicates", "/curation/duplicates/groups", in_project)
    yield Question("Datasets", "/datasets/versions", in_project)
    yield Question("Dataset: overview", f"/datasets/versions/{version}", {})
    rows = f"/datasets/versions/{version}/rows"
    yield Question("Dataset: rows", rows, {})
    yield Question("Dataset: rows to check", rows, {"check": "failed"})
    yield Question("Dataset: find a text", rows, {"text": "question 4999999"})
    yield Question("Dataset: test rows", rows, {"split": "test"})
    yield Question("Dataset: mix", f"/datasets/versions/{version}/mix", {})
    yield Question("Dataset: overlaps", f"/datasets/versions/{version}/overlaps", {})
    yield Question("Requests", "/router/log", {})
    yield Question("Requests: one project", "/router/log", in_project)
    yield Question("Requests that failed", "/router/log", {"result": "failed"})
    yield Question("Costs", "/cost/entries", {})
    yield Question("Costs: totals", "/cost/totals", {"group_by": "project"})
    yield Question("Models", "/registry/versions", {})
    yield Question("Decisions", "/registry/gates", {})
    yield Question("Activity", "/security/activity", {})
    yield Question("Activity: one project", "/security/activity", in_project)
    yield Question("Jobs", "/core/jobs", {})


def measure(client: httpx.Client, place: Filled, *, times: int = 20) -> list[Took]:
    """Ask for the first pages of each list again and again. A list that does not work is named, not measured."""
    found = []
    for question in questions(place):
        took: list[float] = []
        cursor: str | None = None
        problem = ""
        for number in range(times):
            asked = {**question.filters, **({"cursor": cursor} if cursor else {})}
            began = time.monotonic()
            answer = _ask(client, question.path, asked)
            took.append(time.monotonic() - began)
            if answer.is_error:
                problem = f"does not work: {answer.status_code} {answer.json().get('code')}"
                break
            body = answer.json()
            # A person scrolls on for some pages, and then starts again.
            goes_on = isinstance(body, dict) and number % PAGES != PAGES - 1
            cursor = body.get("next_cursor") if goes_on else None
            if len(took) >= 5 and sum(took) > 30:
                break  # It is slow, and more of the same says nothing new.
        found.append(Took(question.name, statistics.median(took), _p95(took), max(took), problem))
    return found


def together(rounds: list[list[Took]]) -> list[Took]:
    """What several short measurements of the same lists found."""
    found = []
    for same in zip(*rounds, strict=False):
        took = [it.slowest for it in same]
        problem = next((it.problem for it in same if it.problem), "")
        found.append(Took(same[0].name, statistics.median(took), _p95(took), max(took), problem))
    return found


def _ask(client: httpx.Client, path: str, params: Mapping[str, Any]) -> httpx.Response:
    try:
        return client.get(path, params=params)
    except httpx.ReadError:  # The server closes a connection after an error in the request before.
        return client.get(path, params=params)


def _p95(took: list[float]) -> float:
    """The smallest time that at least 95% of them stay within."""
    return sorted(took)[math.ceil(0.95 * len(took)) - 1]


def table(found: list[Took]) -> str:
    """The result as Markdown. The slow ones are marked in words."""
    lines = ["| List | Median | p95 | Slowest | |", "| --- | --- | --- | --- | --- |"]
    for it in found:
        mark = it.problem or ("" if it.p95 < TARGET else "too slow")
        lines.append(
            f"| {it.name} | {it.median:.2f} s | {it.p95:.2f} s | {it.slowest:.2f} s | {mark} |"
        )
    return "\n".join(lines)
