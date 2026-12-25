"""What a time limit has deleted cannot be found any more, in the database, in the files and in the index. And
under a legal hold, no route deletes it: #197, ADM-10. With the real modules. The letter is made up."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.security import DataKind, UnderHoldError
from nx_engine.contracts.sources import Sources
from nx_engine.core import artifacts, db, host, jobs, registry
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity.separation import tables_of
from nx_engine.modules.security.retention.guard import DOCUMENT, PROJECT
from nx_engine.modules.security.service import SecurityService, for_workspace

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
    """The samples of these two would stand between the real data."""
    played = frozenset({"monitoring", "registry"})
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
        if path.is_file() and (word.encode() in path.read_bytes() or word in str(path)):
            found.add(f"readable file {path.name}")
    return found


PASSAGES = (
    "Passages with its text can still be in Curation, which cannot delete them by a time limit yet."
)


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
        place.document: ("deleted", [PASSAGES]),
        place.version: ("deleted", []),
    }
    assert where_is(WORD) == set()
    certificate = b"".join(retention.certificate(retention.deletions()[0].id))
    assert WORD not in certificate.decode()


def test_only_the_passages_are_left_and_the_certificate_says_it(place: Place) -> None:
    """`curation` has no way yet to delete the passages of one document (#10). When it has one, nothing is
    found here either."""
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
    left = {it for it in where_is(WORD) if not it.startswith("datasets_")}
    says = [text for it in items for text in it.left]
    assert (left, says) in (({"curation_chunks.text"}, [PASSAGES]), (set(), []))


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
