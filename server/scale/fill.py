"""Fills a team server with made-up data through its own API, and notes how long each step takes."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import batched
from typing import Any

import boto3  # type: ignore[import-untyped]  # egress: a tool of the developers
import httpx
import sqlalchemy as sa

from . import made_up
from .a_server import Running, Storage

DOCUMENTS = "made-up-documents"
"""The bucket that plays the source of a customer."""
SMALL_PROJECTS = 10
SMALL_DOCUMENTS = 50
SMALL_PAIRS = 200
ENDED = ("succeeded", "failed", "cancelled")


MADE_UP = """
FROM generate_series(CAST(:first AS bigint), CAST(:last AS bigint)) n
CROSS JOIN LATERAL (SELECT mod(n * 7919, 40) AS agent) a
CROSS JOIN LATERAL (SELECT mod(a.agent * 3 + mod(n / 40, 3), 25) AS task) t
CROSS JOIN LATERAL (SELECT mod(t.task * 5 + CASE WHEN mod(n, 10) = 0 THEN 1 ELSE 0 END, 12) AS target) g
"""
"""Request n. Each agent has three tasks, and each task has one model and a second one for a tenth of the requests."""
AT = "now() - interval '30 days' * (1 - n::float / :count)"
ID = "lpad(to_hex(n), 8, '0') || '-0000-7000-8000-000000000000'"
PROJECT = "(CAST(:projects AS text[]))[CASE WHEN a.agent < 36 THEN 1 ELSE 2 END]"
AGENT = "'sample-agent-' || a.agent"
TARGET = "'sample-target-' || g.target"
MICROS = "1000 + mod(n, 5000)"
LOG = {
    "position": "n",
    "id": ID,
    "at": AT,
    "operation": "'chat/completions'",  # llm: a word in a made-up log
    # Nine agents in ten belong to the large project.
    "project_id": PROJECT,
    "agent_id": AGENT,
    "key_id": "'sample-key-' || a.agent",
    "task": "'sample-task-' || t.task",
    "unknown_task": "false",
    "policy_version_id": "'sample-policy-' || n * 40 / (:count + 1)",
    "policy_number": "1",
    "explanation": "'sample-explanation'",
    "costs": "'[1500000, 2500000]'",
    "target_id": TARGET,
    "kind": "'open'",
    "result": "CASE WHEN mod(n, 100) = 7 THEN 'failed' ELSE 'answered' END",
    "status": "200",
    "input_tokens": "1000 + mod(n, 1200)",
    "output_tokens": "200 + mod(n, 400)",
    "cost_micros": MICROS,
    "cost_picos": "mod(n, 1000000)",
    "currency": "'USD'",
    "price_id": "'sample-price'",
    "first_token_ms": "50 + mod(n, 850)",
    "total_ms": "900 + mod(n, 8000)",
    "added_ms": "1 + mod(n, 5)",
    "streamed": "true",
    "is_test": "false",
    "user_digest": "md5((mod(n, 20000))::text)",
    "conversation_digest": "md5((mod(n, 200000))::text)",
}
LEDGER = {
    "sequence": "n",
    "id": ID,
    "key": ID,
    "digest": "md5(n::text)",
    "recorded_at": AT,
    "occurred_at": AT,
    "activity": "'serving'",
    "project_id": PROJECT,
    "agent_id": AGENT,
    "source_kind": "'request'",
    "source_id": ID,
    "item": TARGET,
    "path": "'sample-path'",
    "input_tokens": LOG["input_tokens"],
    "output_tokens": LOG["output_tokens"],
    "usage_estimated": "false",
    "measured": "false",
    "basis": "'calculated'",
    "amount_micros": MICROS,
    "amount_picos": LOG["cost_picos"],
    "currency": "'USD'",
    "price_id": "'sample-price'",
    "notes": "'[]'",
    "note": "''",
}


@dataclass
class Times:
    """How long each step took, in seconds."""

    steps: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def of(self, step: str) -> Iterator[None]:
        """Measure a step, and say so at once."""
        began = time.monotonic()
        yield
        self.steps[step] = round(time.monotonic() - began, 1)
        print(f"  {step}: {self.steps[step]:,} s", flush=True)


@dataclass(frozen=True, slots=True)
class Filled:
    """What the lists are asked for."""

    project: str
    line: str
    version: str
    source: str


def done(answer: httpx.Response) -> Any:
    """The answer, or the end of the measurement with the reason of the server."""
    if answer.is_error:
        raise SystemExit(f"{answer.request.method} {answer.request.url}: {answer.text[:2000]}")
    return answer.json() if answer.content else None


def wait(client: httpx.Client, job: str, *, look: Callable[[], None] = lambda: None) -> Any:
    """Wait for the end of a job. `look` runs once a second meanwhile."""
    while (found := done(client.get(f"/core/jobs/{job}")))["state"] not in ENDED:
        look()
        time.sleep(0.2 if (found["seconds"] or 0) < 10 else 1)
    if found["state"] != "succeeded":
        raise SystemExit(f"{found['title']}: {found['state']}, {found['reason']}")
    return found


def allow(client: httpx.Client, project_id: str, refused: httpx.Response) -> None:
    """Decide what the app wants a person to decide first."""
    if refused.status_code != 409 or refused.json()["code"] != "registry.gate_open":
        raise SystemExit(f"This was expected to need a decision: {refused.text[:2000]}")
    question = {"project_id": project_id, "state": "open"}
    for gate in done(client.get("/registry/gates", params=question))["items"]:
        shown = done(client.get(f"/registry/gates/{gate['id']}"))["seen"]
        body = {"seen": shown, "approve": True, "reason": "Sample: made up for a measurement"}
        done(client.post(f"/registry/gates/{gate['id']}/decision", json=body))


def put_documents(storage: Storage, count: int) -> None:
    """Put the made-up documents into the bucket that plays the source."""
    client = boto3.client(
        "s3",
        endpoint_url=storage.address,
        aws_access_key_id=storage.key,
        aws_secret_access_key=storage.secret,
        region_name="us-east-1",
    )

    def put(number: int) -> None:
        path, content = made_up.document(number)
        client.put_object(Bucket=DOCUMENTS, Key=f"{count}/{path}", Body=content)

    with ThreadPoolExecutor(16) as pool:
        for some in batched(range(count), 1000):
            list(pool.map(put, some))


def project(
    client: httpx.Client, times: Times, storage: Storage, name: str, documents: int, count: int
) -> Filled:
    """A project with documents from the bucket and one dataset of question and answer pairs."""
    about = {"name": name, "business_unit": "Sample", "owner_name": "Sample"}
    project_id = done(client.post("/projects", json=about))["id"]
    line = {"name": name, "task_description": "Sample: answer questions", "owner_name": "Sample"}
    line_id = done(client.post(f"/projects/{project_id}/lines", json=line))["id"]

    host = storage.address.split("://")[1]
    source = {
        "project_id": project_id,
        "name": name,
        "kind": "s3",
        "settings": {
            "store": "inside",
            "address": storage.address,
            "key_id": storage.key,
            "bucket": DOCUMENTS,
            "prefix": f"{documents}/",
        },
        "secrets": {"secret_key": storage.secret},
        "allow_addresses": [host],
    }
    source_id = done(client.post("/sources/connections", json=source))["id"]
    sync = f"/sources/connections/{source_id}/syncs"
    allow(client, project_id, client.post(sync))
    for step in ("read all documents", "look again, nothing changed"):
        with times.of(f"{name}: {step}"):
            wait(client, done(client.post(sync))["job_id"])

    draft = {"project_id": project_id, "line_id": line_id, "name": name}
    version_id = done(client.post("/datasets/versions", json=draft))["id"]
    with times.of(f"{name}: send the file with the pairs"):
        content = (b"".join(some) for some in batched(made_up.pairs(count), 2000))
        file = done(
            client.post("/datasets/files", params={"name": "sample.jsonl"}, content=content)
        )
    settings = {"written_by": "people", "licence": "Made up for a measurement"}
    order = {"digest": file["digest"], "name": file["name"], "settings": settings}
    with times.of(f"{name}: read the pairs into the dataset"):
        job = done(client.post(f"/datasets/versions/{version_id}/imports", json=order))["job_id"]
        wait(client, job)
    return Filled(project_id, line_id, version_id, source_id)


def find(client: httpx.Client, name: str) -> Filled | None:
    """The project of an earlier measurement."""
    projects = done(client.get("/projects"))["items"]
    project_id = next((it["id"] for it in projects if it["name"] == name), None)
    if project_id is None:
        return None
    in_project = {"project_id": project_id}
    [line] = done(client.get(f"/projects/{project_id}/lines"))["items"]
    [version] = done(client.get("/datasets/versions", params=in_project))["items"]
    [source] = done(client.get("/sources/connections", params=in_project))["items"]
    return Filled(project_id, line["id"], version["id"], source["id"])


def requests(server: Running, client: httpx.Client, project_ids: list[str], count: int) -> None:
    """Write the log and the ledger of a month straight into the database. Through the gateway, this would take a
    month. Then the server adds them up, as it does with real requests."""
    agent = {"name": "Sample", "project_id": project_ids[0]}
    done(client.post("/router/agents", json=agent))
    explanation = json.dumps(
        {
            "rule_ids": ["sample-rule"],
            "limit_ids": [],
            "plan": ["sample-target-0", "sample-target-1"],
            "reason": "Sample: made up for a measurement. " * 4,
            "candidates": [
                {
                    "target_id": f"sample-target-{number}",
                    "target_name": f"Sample: model {number}",
                    "kind": "open",
                    "verdict": "chosen" if number == 0 else "not_needed",
                    "reason_code": "router.price",
                    "reason": "It passed the tests.",
                    "proof": None,
                    "version_id": None,
                    "currency": "USD",
                    "price_id": "sample-price",
                }
                for number in range(2)
            ],
        }
    )
    engine = sa.create_engine(server.database)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(
            sa.text("INSERT INTO router_explanations (digest, content) VALUES (:digest, :content)"),
            {"digest": "sample-explanation", "content": explanation},
        )
        # First of all, or the router starts to send these costs to the ledger too.
        connection.execute(
            sa.text(
                "UPDATE router_gateway SET ledger_position = :count, ledger_sequence = :count, ledger_cursor = :cursor"
            ),
            {"count": count, "cursor": str(count)},
        )
        for first in range(1, count + 1, 500_000):
            numbers = {"first": first, "last": min(count, first + 499_999), "count": count}
            for table, values in (("router_decisions", LOG), ("cost_entries", LEDGER)):
                columns = ", ".join(f'"{name}"' for name in values)
                question = (
                    f"INSERT INTO {table} ({columns}) SELECT {', '.join(values.values())} {MADE_UP}"
                )
                connection.execute(sa.text(question), {**numbers, "projects": project_ids})
        connection.execute(
            sa.text("SELECT setval(pg_get_serial_sequence('cost_entries', 'sequence'), :count)"),
            {"count": count},
        )
        # The newest requests are in no sum yet, so this ends before the last one.
        while (summed := _summed(connection)) is not None and summed <= count - 10_000:
            time.sleep(1)
    engine.dispose()


def change_a_row(client: httpx.Client, version: str) -> None:
    """Leave one row out, and wait for the checks that a very large dataset runs in the background."""
    place = f"/datasets/versions/{version}"
    [row, *_] = done(client.get(f"{place}/rows"))["items"]
    done(client.post(f"{place}/rows/leave-out", json={"row_ids": [row["row_id"]]}))
    while done(client.get(place))["overlap"]["out_of_date"]:
        time.sleep(2)


def has_no_requests(database: str) -> bool:
    """Nobody has written the log yet."""
    engine = sa.create_engine(database)
    with engine.connect() as connection:
        found = connection.scalar(sa.text("SELECT 1 FROM router_decisions LIMIT 1"))
    engine.dispose()
    return found is None


def _summed(connection: sa.Connection) -> int | None:
    """How far the router has added up its log. None: this version of it keeps no sums."""
    names = {it["name"] for it in sa.inspect(connection).get_columns("router_gateway")}
    if "summed_position" not in names:
        return None
    return int(connection.scalar(sa.text("SELECT summed_position FROM router_gateway")) or 0)


def tidy(database: str) -> None:
    """Let PostgreSQL look at the tables, as it does by itself some minutes after they have grown."""
    engine = sa.create_engine(database)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(sa.text("VACUUM ANALYZE"))
    engine.dispose()
