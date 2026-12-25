"""Publishing from a desktop to a team server (E02.2). The test for real, with two engines, is in `server/tests`."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
import pytest
from nx_engine import __version__
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.desktop import Desktop
from nx_engine.contracts.registry import GateKind, GateRequest, Gates, GateSubject, Registry
from nx_engine.contracts.security import AuditResult, Right, Security
from nx_engine.core import db, host, jobs, registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.publishing import arrivals, sending
from nx_engine.modules.publishing.models import ArrivalRow
from nx_engine.modules.publishing.tests.conftest import Both


def publish(both: Both, **more: Any) -> dict[str, Any]:
    """Begin, and wait for the job. Returns the sending as it is at the end."""
    answer = both.client.post("/api/v1/publishing/sendings", json=both.body(**more))
    assert answer.status_code == 201, answer.text
    return wait_for(both, answer.json())


def wait_for(both: Both, begun: dict[str, Any]) -> dict[str, Any]:
    jobs.wait(begun["job_id"], seconds=60)
    found: dict[str, Any] = both.get(f"publishing/sendings/{begun['id']}")
    return found


def noted(action: str) -> list[Any]:
    security: Any = registry.get(Security)
    return [it for it in security.audit.entries if it.action == action]


def files(both: Both) -> list[str]:
    folder = host.workspace().folder
    return [it.name for part in ("arrivals", "sendings") for it in (folder / part).glob("*")]


def test_a_published_version_arrives_as_a_candidate_with_its_results(both: Both) -> None:
    gates: Any = registry.get(Gates)
    subject = GateSubject(type="version", id=both.version.id, name="Triage v1", version="1")
    gates.open_gate(
        GateRequest(
            kind=GateKind.PROMOTION, project_id=both.here, title="Release v1", subjects=(subject,)
        )
    )
    gates.approve_all("Good enough for my team.")

    done = publish(both)

    assert done["state"] == "arrived", done
    [line] = both.lines_there()
    assert line["name"] == "Triage"
    assert line["task_description"] == "Sorts."
    assert done["line_there"] == line["id"]
    [(line_id, note, size)] = both.exports.taken
    assert line_id == line["id"]
    assert "Ana Diaz" not in note  # the server names who it knows, not who the desktop says
    assert "v1 of “Triage”" in note
    assert int(done["size_bytes"]) == size == both.wire.sent_bytes
    made = registry.get(Registry).get(done["version_there"])
    assert made.status == "candidate"
    assert not registry.get(Registry).can_serve(made.id).allowed

    origin = both.get(f"publishing/origins/{made.id}")["origin"]
    assert origin["number_there"] == 1
    assert origin["has_rows"] is True
    assert origin["notes"][0] == "Made-up claims, version 1: A made-up problem."
    assert "somebody has to accept it here before it can be loaded" in origin["notes"][1]
    assert [it["run_id"] for it in origin["scores"]] == [it.id for it in both.exports.runs]
    assert origin["scores"][0]["test_set_name"] == "Made-up claims"
    first = both.exports.runs[0].score
    assert first
    assert (origin["scores"][0]["cases"], origin["scores"][0]["passed"]) == (
        first.cases,
        first.passed,
    )
    assert [it["reason"] for it in origin["decisions"]] == ["Good enough for my team."]
    assert files(both) == []


def test_both_sides_note_who_published_what(both: Both) -> None:
    done = publish(both)
    there = noted("publishing.version_taken_in")[0]
    here = noted("publishing.version_sent")
    assert there.project_id == both.there
    assert there.details["version_id"] == done["version_there"]
    assert there.details["source_version_id"] == both.version.id
    assert [it.result for it in here] == [AuditResult.STARTED, AuditResult.SUCCEEDED]
    assert here[-1].object_id == both.version.id
    assert here[-1].details["version_there"] == done["version_there"]
    assert here[-1].details["digest"] == there.details["digest"]


def test_nothing_leaves_the_computer_before_the_user_has_seen_the_list(both: Both) -> None:
    plan = both.plan()
    assert plan["line_name"] == "Triage"
    assert int(plan["size_bytes"]) == sum(int(it["size_bytes"]) for it in plan["parts"])
    assert [(it["kind"], it["name"], it["files"]) for it in plan["parts"]] == [
        ("adapter", "", 1),
        ("evaluation", "", 2),
        ("dataset", "SAMPLE dataset, version 1", 1),
        ("tests", "Made-up claims, version 1", 1),
    ]
    without = both.plan(with_rows=False)
    assert without["with_rows"] is False
    assert {it["kind"] for it in without["parts"]} == {"adapter", "evaluation"}
    assert without["left_out"] == [{"what": "The rows", "reason": "Not wanted."}]
    assert both.wire.requests == []


def test_two_presses_of_the_same_button_send_once(both: Both) -> None:
    body = both.body() | {"key": new_id()}
    first = both.client.post("/api/v1/publishing/sendings", json=body).json()
    second = both.client.post("/api/v1/publishing/sendings", json=body).json()
    assert second["id"] == first["id"]
    assert wait_for(both, first)["state"] == "arrived"
    assert len(both.get(f"publishing/sendings?version_id={both.version.id}")) == 1
    assert len(both.exports.taken) == 1


def test_an_upload_that_breaks_off_in_the_middle_goes_on_there(
    both: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sending, "PATIENCE", 0.0)

    def cut(number: int) -> None:
        if number > 1:
            raise httpx.ConnectError("made up: the cable is out")

    both.wire.on_part = cut
    begun = both.client.post("/api/v1/publishing/sendings", json=both.body()).json()
    stopped = wait_for(both, begun)
    assert stopped["state"] == "stopped"
    assert "nx.example.com" in stopped["problem"] or "Made-up server" in stopped["problem"]
    assert int(stopped["received_bytes"]) == 8_000_000
    both.wire.on_part = None

    gone_on = both.client.post(f"/api/v1/publishing/sendings/{begun['id']}/again")
    assert gone_on.status_code == 200, gone_on.text
    done = wait_for(both, gone_on.json())
    assert done["state"] == "arrived"
    assert both.wire.sent_bytes == int(done["size_bytes"]), "nothing was sent twice"


def test_a_part_that_arrives_without_its_answer_is_not_added_twice(both: Both) -> None:
    lost: list[int] = []

    def lose(number: int) -> httpx.Response | None:
        if number == 1 and not lost:
            lost.append(number)
            both.wire(httpx.Request("GET", "https://nx.example.com/api/v1/publishing/places"))
            raise httpx.ReadTimeout("made up: the answer is lost")
        return None

    both.wire.on_part = lose
    assert publish(both)["state"] == "arrived"


def test_a_part_in_the_wrong_place_is_refused_with_the_right_one(both: Both) -> None:
    arrival = begin(both, b"x" * 100)
    path = f"/api/v1/publishing/arrivals/{arrival['id']}"

    def put(start: int, content: bytes, digest: str | None = None) -> Any:
        found = digest or hashlib.sha256(content).hexdigest()
        return both.client.put(f"{path}/parts?start={start}&digest={found}", content=content)

    assert put(0, b"x" * 60).json()["received_bytes"] == "60"
    again = put(0, b"x" * 60)
    assert (again.status_code, again.json()["code"]) == (409, "publishing.wrong_place")
    assert put(60, b"x" * 41).status_code == 409, "more than was announced"
    assert put(60, b"x" * 40, "0" * 64).json()["code"] == "publishing.part_damaged"
    assert both.get(f"publishing/arrivals/{arrival['id']}")["received_bytes"] == "60"
    early = both.client.post(f"{path}/finish")
    assert early.json()["code"] == "publishing.wrong_place"


def test_a_file_that_is_not_the_announced_one_is_not_taken_in(both: Both) -> None:
    arrival = begin(both, b"x" * 100, digest="0" * 64)
    path = f"/api/v1/publishing/arrivals/{arrival['id']}"
    content = b"x" * 100
    digest = hashlib.sha256(content).hexdigest()
    assert both.client.put(f"{path}/parts?start=0&digest={digest}", content=content).is_success
    job_id = arrivals.finish(arrival["id"]).id
    assert job_id
    ended = settled(both, arrival["id"])
    assert ended["state"] == "refused"
    assert "arrived damaged" in ended["problem"]
    assert both.exports.taken == []
    assert files(both) == []


def settled(both: Both, arrival_id: str) -> dict[str, Any]:
    with db.read_session() as session:
        row = session.get(ArrivalRow, arrival_id)
        assert row
        assert row.job_id
    jobs.wait(row.job_id, seconds=60)
    found: dict[str, Any] = both.get(f"publishing/arrivals/{arrival_id}")
    return found


def said(both: Both, **more: Any) -> dict[str, Any]:
    return {
        "app_version": "0.0.1",
        "computer": "made-up-laptop",
        "project_id": both.there,
        "source_line_id": both.version.line_id,
        "source_version_id": both.version.id,
        "line_name": "Triage",
        "number": 1,
        "models": [],
        "has_rows": True,
        **more,
    }


def begin(both: Both, content: bytes, *, digest: str | None = None) -> dict[str, Any]:
    line = both.client.post(
        f"/api/v1/projects/{both.there}/lines",
        json={"name": new_id(), "task_description": "", "owner_name": "Ana"},
    ).json()
    body = {
        "announcement": said(both),
        "line_id": line["id"],
        "size_bytes": len(content),
        "digest": digest or hashlib.sha256(content).hexdigest(),
    }
    answer = both.client.post("/api/v1/publishing/arrivals", json=body)
    assert answer.status_code == 201, answer.text
    found: dict[str, Any] = answer.json()
    return found


# --- Corner cases of the issue --------------------------------------------------------------------------------


def test_a_server_that_is_older_than_the_app_refuses_with_both_versions(both: Both) -> None:
    answer = both.client.post(
        "/api/v1/publishing/arrivals/check", json=said(both, app_version="99.1.0")
    )
    assert answer.status_code == 409
    assert answer.json()["code"] == "publishing.server_too_old"
    assert "99.1.0" in answer.json()["detail"]
    assert __version__ in answer.json()["detail"]


def test_a_server_from_before_this_function_is_named_with_its_version(both: Both) -> None:
    servers: Any = registry.get(Desktop).servers
    servers.respond = lambda _: httpx.Response(404, json={"detail": "Not Found"})
    answer = both.client.post("/api/v1/publishing/sendings", json=both.body())
    assert answer.status_code == 409
    assert answer.json()["code"] == "publishing.no_publishing_there"
    assert "0.1.0" in answer.json()["detail"]


def test_a_blocked_base_model_is_refused_before_the_upload_with_the_rule(both: Both) -> None:
    catalogue: Any = registry.get(Catalogue)
    catalogue.block(both.version.base.model_id, "Rule 7 of the made-up company forbids it.")
    answer = both.client.post("/api/v1/publishing/sendings", json=both.body())
    assert answer.status_code == 409, answer.text
    assert "Rule 7 of the made-up company forbids it." in answer.json()["detail"]
    assert both.wire.parts == 0
    assert both.lines_there() == []
    assert both.get(f"publishing/sendings?version_id={both.version.id}") == []


def test_a_blocked_teacher_is_refused_too(both: Both) -> None:
    models = [{"model_id": "nobody-knows-it", "name": "Made-up teacher", "is_teacher": True}]
    answer = both.client.post("/api/v1/publishing/arrivals/check", json=said(both, models=models))
    assert answer.json()["code"] == "publishing.not_allowed_there"
    assert "“Made-up teacher” is a teacher of it" in answer.json()["detail"]


def test_a_line_that_is_published_twice_stays_one_line(both: Both) -> None:
    first = publish(both)
    new = sample_new_version("trained again", both.version.line_id)
    another = registry.get(Registry).register(replace(new, base=both.version.base, teachers=()))
    second = publish(both, version_id=another.id)
    assert len(both.lines_there()) == 1
    assert second["line_there"] == first["line_there"]
    assert second["version_there"] != first["version_there"]


def test_a_line_with_a_name_that_is_taken_there_gets_the_name_of_the_computer(both: Both) -> None:
    taken = {"name": "Triage", "task_description": "Another one.", "owner_name": "Ben"}
    assert both.client.post(f"/api/v1/projects/{both.there}/lines", json=taken).is_success
    publish(both)
    assert len(both.lines_there()) == 2
    assert {it["name"].split(" (")[0] for it in both.lines_there()} == {"Triage"}


def test_an_upload_stops_when_the_person_loses_access(both: Both) -> None:
    security: Any = registry.get(Security)
    ana = security.identity.add("Ana", Right.BUILD)
    security.identity.acting = replace_actor(security.identity.acting, ana.id)

    def refuse(number: int) -> httpx.Response | None:
        if number == 1:
            return None
        said = {"code": "security.right_required", "title": "No", "detail": "No.", "next_step": "."}
        return httpx.Response(403, json=said)

    both.wire.on_part = refuse
    stopped = publish(both)
    assert stopped["state"] == "stopped"
    assert "does not let you add to this project any more" in stopped["problem"]
    assert both.wire.parts == 2, "it did not go on trying"

    assert any(name.endswith(".part") for name in files(both))
    security.identity.known[ana.id] = (ana, frozenset())
    assert arrivals.tidy() == 1
    assert not any(name.endswith(".part") for name in files(both))
    assert noted("publishing.arrival_removed")[0].details["why"] == "access_ended"


def replace_actor(actor: Any, person_id: str) -> Any:
    return replace(actor, id=person_id)


def test_nobody_sees_the_upload_of_somebody_else(both: Both) -> None:
    arrival = begin(both, b"x" * 100)
    security: Any = registry.get(Security)
    security.identity.acting = replace_actor(security.identity.acting, "somebody-else")
    answer = both.client.get(f"/api/v1/publishing/arrivals/{arrival['id']}")
    assert answer.status_code == 404


def test_rows_that_may_not_leave_stay_and_the_server_says_so(both: Both) -> None:
    done = publish(both, with_rows=False)
    [export] = both.exports.exports.values()
    assert not export.content.datasets
    assert export.content.tests[0].path is None, "the cases are texts from the documents too"
    origin = both.get(f"publishing/origins/{done['version_there']}")["origin"]
    assert origin["has_rows"] is False


# --- What else can go wrong ------------------------------------------------------------------------------------


def test_a_gateway_that_allows_less_gets_smaller_parts(both: Both) -> None:
    sizes: list[int] = []

    def limit(number: int) -> httpx.Response | None:
        method_size = both.wire.sizes[-1]
        sizes.append(method_size)
        return httpx.Response(413, text="<html>") if method_size > 1_000_000 else None

    both.wire.on_part = limit
    assert publish(both)["state"] == "arrived"
    assert max(sizes) == 8_000_000
    assert sizes[-2] == 1_000_000


def test_what_registry_refuses_reaches_the_person_who_published(both: Both) -> None:
    both.exports.refuse = InvalidError("The adapter is made up.", next_step="Train it again.")
    done = publish(both)
    assert (done["state"], done["problem"], done["next_step"]) == (
        "stopped",
        "The adapter is made up.",
        "Train it again.",
    )
    assert noted("publishing.arrival_refused")
    assert not any(name.endswith(".part") for name in files(both))


def test_giving_up_removes_the_file_here(both: Both) -> None:
    begun = both.client.post("/api/v1/publishing/sendings", json=both.body()).json()
    jobs.cancel(begun["job_id"])
    ended = wait_for(both, begun)
    assert ended["state"] in ("given_up", "arrived")
    assert not any(name.endswith(".zip") for name in files(both))


def test_uploads_that_nobody_finishes_go_after_a_day(both: Both) -> None:
    arrival = begin(both, b"x" * 100)
    assert arrivals.tidy() == 0
    assert arrivals.tidy(lambda: utc_now() + timedelta(days=1, minutes=1)) == 1
    assert both.client.get(f"/api/v1/publishing/arrivals/{arrival['id']}").status_code == 404
    assert files(both) == []


def test_an_app_of_one_person_takes_nothing(both: Both, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.Host, "is_server", property(lambda _: False))
    answer = both.client.post("/api/v1/publishing/arrivals/check", json=said(both))
    assert answer.json()["code"] == "publishing.not_a_server"
