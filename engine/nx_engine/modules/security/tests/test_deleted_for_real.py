"""What a time limit has deleted cannot be found any more, in the database, in the files and in the index. And
under a legal hold, no route deletes it: #197, ADM-10. With the real modules. The letter is made up."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.registry import DatasetRef, FileRole, Registry, VersionFile
from nx_engine.contracts.security import DataKind, UnderHoldError
from nx_engine.contracts.sources import Sources
from nx_engine.contracts.traces import CapturedRequest, Delivery, Traces
from nx_engine.core import artifacts, db, host, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.security.identity.separation import tables_of
from nx_engine.modules.security.retention.guard import DOCUMENT, PROJECT
from nx_engine.modules.security.retention.questions import Choice
from nx_engine.modules.security.service import SecurityService, for_workspace
from nx_engine.modules.security.tests.one_row_each import TABLES, Filler

API = "/api/v1"
WORD = "Kranichfeld"
"""In the text of the letter and in a row of the dataset, and nowhere else in the app."""
LETTER = (
    f"{WORD} pumps need new oil once a year. "
    + "Close the valve before you open the pump, and wait until it is cold. " * 8
)


@dataclass
class Place:
    client: TestClient
    security: SecurityService
    project: str
    document: str
    line: str
    version: str

    def ask(self, method: str, path: str, status: int = 200, **more: Any) -> Any:
        return ok(self.client.request(method, f"{API}/{path}", **more), status)

    def run(self, path: str) -> dict[str, Any]:
        found = self.ask("POST", f"curation/{path}", 202, json={"project_id": self.project})
        job = jobs.wait(found["id"])
        if job.state == "failed" and db.current().file is None:
            pytest.skip("not run: `curation` does not work on PostgreSQL yet (#10)")
        assert job.state == "succeeded", job.reason
        return dict(job.result)

    def later(self, days: int) -> None:
        retention = self.security.retention
        moment = datetime.now(UTC) + timedelta(days=days)
        for part in (retention, retention.limits, retention.holds, retention.questions):
            setattr(part, "now" if part is retention else "_now", lambda: moment)


def ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The samples of this one would stand between the real data."""
    played = frozenset({"monitoring"})
    return replace(
        settings,
        enable_modules=frozenset(it.name for it in all_modules()) - played,
        disable_modules=played,
    )


@pytest.fixture
def place(client: TestClient) -> Place:
    """A project with a letter and with a frozen version of a dataset."""
    owner = {"owner_name": "Ana Diaz"}
    body = {"name": "Pumps", "business_unit": "Service", **owner}
    project = ok(client.post(f"{API}/projects", json=body), 201)["id"]
    body = {"name": "Answers", "task_description": "Answer questions about pumps", **owner}
    line = ok(client.post(f"{API}/projects/{project}/lines", json=body), 201)["id"]

    here = {"project_id": project}
    batch = ok(client.post(f"{API}/sources/uploads", json=here), 201)
    upload = f"{API}/sources/uploads/{batch['source_id']}/{batch['batch_id']}"
    ok(client.put(f"{upload}/file", params={"path": "Pumps/oil.txt"}, content=LETTER.encode()), 204)
    assert jobs.wait(ok(client.post(f"{upload}/finish"), 202)["job_id"]).state == "succeeded"
    for job in ok(client.get(f"{API}/core/jobs", params={"state": "active"}))["items"]:
        jobs.wait(job["id"])
    (document,) = ok(client.get(f"{API}/sources/documents", params=here))["items"]

    datasets = registry.get(Datasets)
    draft = datasets.create_draft(project_id=project, name="Questions about pumps")
    question = Message(role="user", content=f"How often do {WORD} pumps need oil?")
    answer = Message(role="assistant", content="Once a year.")
    row = NewRow(kind=RowKind.CHAT, messages=(question, answer), origin=RowOrigin.IMPORT)
    datasets.add_rows(draft.id, [row])
    version = datasets.freeze(draft.id)
    return Place(client, for_workspace(), project, document["id"], line, version.id)


def where_is(word: str) -> set[str]:
    """Every column of every table, and every file of the workspace, in which this word stands."""
    found = set[str]()
    tables = tables_of(all_modules())
    with db.read_session() as session:
        there = sa.inspect(session.connection()).get_table_names()
        for name in there:
            if name not in tables:
                continue
            for row in session.execute(sa.select(tables[name])).mappings():
                found |= {f"{name}.{key}" for key, value in row.items() if word in str(value)}
        digests = session.scalars(sa.select(tables["core_files"].c.digest)).all()
    for digest in digests:
        with artifacts.open(digest) as file:
            if word.encode() in file.read():
                found.add(f"file of the kind {artifacts.get(digest).kind}")
    for path in host.workspace().folder.rglob("*"):
        if path.name.endswith("-shm"):
            continue  # SQLite's index of the `-wal` file has no text, and Windows keeps it locked
        if path.is_file() and (word.encode() in path.read_bytes() or word in str(path)):
            found.add(f"readable file {path.name}")
    return found


def test_a_letter_and_a_dataset_are_gone_when_their_time_is_over(place: Place) -> None:
    before = where_is(WORD)
    assert {"file of the kind documents", "file of the kind document_text"} < before
    assert any(it.startswith("datasets_row.") for it in before)
    retention = place.security.retention
    for kind in (DataKind.DOCUMENT, DataKind.DATASET):
        retention.set_limit(kind, place.project, 30, is_law=False, why="Rule 7 of our policy")
    place.later(days=29)
    assert retention.run() is None
    place.later(days=31)
    items = {it.id: it for it in retention.items(str(retention.run()))}
    assert {it: (one.state, one.left) for it, one in items.items()} == {
        place.document: ("deleted", []),
        place.version: ("deleted", []),
    }
    assert where_is(WORD) == set()
    certificate = b"".join(retention.certificate(retention.deletions()[0].id))
    assert WORD not in certificate.decode()


def test_the_passages_of_a_letter_go_with_it(place: Place) -> None:
    category = {"name": "Pumps", "description": ""}
    body = {"project_id": place.project, "categories": [category]}
    (listed,) = place.ask("POST", "curation/categories", 201, json=body)
    rules = [{"folder": "Pumps", "category_id": listed["id"]}]
    body = {"project_id": place.project, "rules": rules}
    place.ask("PUT", "curation/categories/folder-rules", json=body)
    for path in ("privacy/checks", "classification/runs", "duplicates/runs", "chunks/runs/repeat"):
        place.run(path)
    assert "curation_chunks.text" in where_is(WORD)
    retention = place.security.retention
    retention.set_limit(DataKind.DOCUMENT, place.project, 30, is_law=False, why="Rule 7")
    place.later(days=31)
    items = retention.items(str(retention.run()))
    assert {it for it in where_is(WORD) if not it.startswith("datasets_")} == set()
    assert [text for it in items for text in it.left] == []


def test_checkpoints_and_model_files_are_gone_too(place: Place) -> None:
    """Each kind is deleted by the keeper of its own module, and searched for afterwards."""
    version = a_model(place)
    run = a_run_that_ended(place)
    there = where_is(WORD)
    assert "readable file model.safetensors" in there, "a checkpoint"
    assert "file of the kind sample" in there, "the weights of the model"
    gone = everything_goes(place)
    assert (gone[DataKind.CHECKPOINT], gone[DataKind.WEIGHTS]) == (run, version)
    assert set(gone) == {DataKind.DOCUMENT, DataKind.CHECKPOINT, DataKind.WEIGHTS}

    retention = place.security.retention
    (question,) = retention.questions.all()
    assert question.object_id == place.version, "a model has learned from the dataset"
    assert {it.partition("_")[0] for it in where_is(WORD)} == {"datasets"}
    retention.questions.decide(question.id, Choice.DELETE, "Nobody needs the old model any more")
    place.later(days=132)
    (item,) = retention.items(str(retention.run()))
    assert (item.kind, item.id, item.left) == (DataKind.DATASET, place.version, [])
    assert where_is(WORD) == set()


def test_requests_to_an_agent_are_gone_too(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    curation = registry.get(Curation)
    if not hasattr(curation, "clean_texts"):  # it comes with #10, and without it no request is kept
        monkeypatch.setattr(curation, "clean_texts", _nothing_to_clean, raising=False)
    a_request(place)
    a_decision_of_the_router(place)
    there = where_is(WORD)
    assert "router_decisions.task" in there and any(it.startswith("traces_") for it in there)
    assert {DataKind.TRACE, DataKind.LOG} <= set(everything_goes(place))
    assert where_is(WORD) == set()
    said = place.ask("GET", f"projects/lines/{place.line}/timeline")["traffic"]["begins"]
    assert said["was_removed"] and "after 90 days" in said["reason"], "the chart says so (#56)"


EVERYTHING = (
    DataKind.DOCUMENT,
    DataKind.DATASET,
    DataKind.CHECKPOINT,
    DataKind.WEIGHTS,
    DataKind.TRACE,
    DataKind.LOG,
)


def everything_goes(place: Place) -> dict[str, str]:
    """One round after the time of every kind. Says what was deleted without a rest."""
    retention = place.security.retention
    for kind in EVERYTHING:
        retention.set_limit(kind, place.project, 90, is_law=False, why="Rule 7 of our policy")
    place.later(days=130)  # the router deletes a whole month when its last day is too old
    items = retention.items(str(retention.run()))
    assert [(it.name, it.problem, it.left) for it in items if it.problem or it.left] == []
    return {it.kind: it.id for it in items if it.state == "deleted"}


def _nothing_to_clean(project_id: str, texts: Sequence[str]) -> SimpleNamespace:
    """Plays the clean-up of personal data. The made-up request has none."""
    return SimpleNamespace(
        texts=tuple(texts),
        redactions={},
        hold_for=(),
        unchecked_languages=(),
        allows_unchecked_language=False,
        redaction_version="played",
    )


def a_model(place: Place) -> str:
    """A version with weights in which the word stands. It is no real model."""
    digest = artifacts.put(BytesIO(f"SAMPLE weights, {WORD}".encode()), "sample")
    file = VersionFile(
        name="adapter_model.safetensors", digest=digest, size_bytes=30, role=FileRole.ADAPTER
    )
    learned_from = registry.get(Datasets).get_version(place.version)
    datasets = (DatasetRef(dataset_version_id=place.version, digest=str(learned_from.digest)),)
    new = replace(sample_new_version(line_id=place.line), datasets=datasets, files=(file,))
    return registry.get(Registry).register(new).id


def a_run_that_ended(place: Place) -> str:
    """The row of a training run, and one checkpoint in its folder."""
    filler = Filler(place.project)
    row = filler.row("training_runs") | {"line_id": place.line, "state": "succeeded"}
    row |= {"ended_at": datetime.now(UTC), "parent_run_id": None}
    with db.session() as session:
        for name, values in reversed(filler.rows.items()):  # what a row points to comes first
            if name not in ("projects_projects", "projects_lines"):
                values = row if name == "training_runs" else values
                session.execute(sa.insert(TABLES[name]).values(**values))
    folder = host.workspace().folder / "runs" / row["id"] / "checkpoints" / "step-10"
    folder.mkdir(parents=True)
    (folder / "model.safetensors").write_text(f"SAMPLE weights, {WORD}", "utf-8")
    return str(row["id"])


def a_request(place: Place) -> None:
    """Somebody asks an agent, and the app keeps the question and the answer."""
    body: dict[str, Any] = {"project_id": place.project, "name": "Service desk"}
    agent = place.ask("POST", "router/agents", 201, json=body)["agent"]["id"]
    body = {"is_on": True, "needs_yes": False, "keep_days": 90, "local_only": True}
    body["reason"] = "Everybody agreed in the contract."
    place.ask("PUT", f"traces/agents/{agent}/capture", json=body)
    messages = [{"role": "user", "content": f"How often do {WORD} pumps need oil?"}]
    request = CapturedRequest(
        id=new_id(),
        agent_id=agent,
        project_id=place.project,
        at=datetime.now(UTC),
        request={"model": "auto", "messages": messages},
        answer={"role": "assistant", "content": "Once a year."},
        is_whole=True,
        finish_reason="stop",
    )
    traces = registry.get(Traces)
    traces.take(Delivery(requests=[request]))
    assert traces.counts().stored == 1, traces.counts()


def a_decision_of_the_router(place: Place) -> None:
    """One line of its log. The costs of it are in the ledger already, or the router would wait for them."""
    filler = Filler(place.project)
    row = filler.row("router_decisions") | {"at": datetime.now(UTC), "task": WORD}
    done = {"ledger_position": row["position"]}
    gateway = TABLES["router_gateway"]
    with db.session() as session:
        if not session.execute(sa.update(gateway).values(**done)).rowcount:  # type: ignore[attr-defined]
            values = filler.row("router_gateway") | {"id": 1} | done
            session.execute(sa.insert(gateway).values(**values))
        session.execute(sa.insert(TABLES["router_decisions"]).values(**row))


def test_no_route_deletes_what_is_under_a_hold(place: Place) -> None:
    before = where_is(WORD)
    place.run("privacy/checks")
    place.security.retention.holds.add(PROJECT, place.project, "Case 12 at the court")
    for path, name in (
        (f"projects/{place.project}", "Pumps"),
        (f"projects/lines/{place.line}", "Answers"),
    ):
        refused = place.ask("DELETE", path, 409, params={"confirm_name": name})
        assert "A legal hold protects this project" in refused["detail"]
    for path in (
        f"datasets/versions/{place.version}",
        f"curation/privacy/documents/{place.document}/original",
    ):
        refused = place.ask("DELETE", path, 403)
        assert refused["code"] == "security.under_hold_so_not_allowed"
    assert where_is(WORD) >= before
    assert registry.get(Sources).get_text(place.document).text == LETTER


def test_a_hold_on_the_letter_leaves_the_rest_free(place: Place) -> None:
    hold = place.security.retention.holds.add(DOCUMENT, place.document, "Case 12 at the court")
    with pytest.raises(UnderHoldError):
        registry.get(Sources).drop_original(place.document, reason="No reason")
    place.ask("DELETE", f"projects/{place.project}", 409, params={"confirm_name": "Pumps"})
    place.ask("DELETE", f"datasets/versions/{place.version}", 204)
    place.security.retention.holds.end(hold.id, "The case is over")
    place.ask("DELETE", f"projects/{place.project}", 409, params={"confirm_name": "Pumps"})
    with db.session() as session:  # a week later
        holds = tables_of(all_modules())["security_holds"]
        session.execute(sa.update(holds).values(ended_at=datetime.now(UTC) - timedelta(days=7)))
    place.ask("DELETE", f"projects/{place.project}", 204, params={"confirm_name": "Pumps"})
    assert where_is(WORD) == set()
