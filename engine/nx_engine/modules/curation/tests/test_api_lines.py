"""The routes for what the concept map does for a model line, as the screen uses them."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from nx_engine.contracts.projects import LineAction
from nx_engine.core import jobs
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.modules.curation.project import CurationOfAProject
from nx_engine.modules.curation.service import CurationService

from .a_line import LINE, TEST_SET
from .conftest import PROJECT, AddDocument, logged
from .test_api_chunks import HERE
from .test_api_privacy import ok
from .test_classification import catalogue, llm
from .test_map_coverage import DAYS, Judge, judge, said
from .test_map_trials import Compared, line

__all__ = ["catalogue", "judge", "line", "llm"]

URL = f"/api/v1/curation/map/lines/{LINE}"


def terms(client: TestClient, **filter: Any) -> list[tuple[str, int, int]]:
    items = ok(client.get(f"{URL}/terms", params=filter))["items"]
    return [(it["name"], it["pairs"], it["cases"]) for it in items]


def test_the_numbers_of_a_line(client: TestClient, line: Compared) -> None:
    [first] = ok(client.get("/api/v1/curation/map/lines", params=HERE))
    assert first == ok(client.get(URL))
    assert (first["line_id"], first["uses_map"], first["is_old"]) == (LINE, False, False)
    assert (first["pairs"], first["cases"], first["blind_cases"]) == (7, 2, 3)
    assert first["chosen_dataset_id"] is None
    assert (first["terms"], first["thin_terms"], first["conflicts"]) == (3, 3, 0)
    assert "Nobody has compared" in first["reason"]
    assert first["dataset"] == first["datasets"][0]

    assert terms(client) == [("excess", 0, 1), ("rider", 1, 0), ("office", 6, 1)]
    assert terms(client, gap="pairs") == [("excess", 0, 1), ("rider", 1, 0)]
    assert terms(client, contains=" OFF ") == [("office", 6, 1)]
    page = ok(client.get(f"{URL}/terms", params={"limit": 2}))
    rest = ok(client.get(f"{URL}/terms", params={"limit": 2, "cursor": page["next_cursor"]}))
    assert [it["name"] for it in rest["items"]] == ["office"] and rest["next_cursor"] is None


def test_the_settings_and_a_count(client: TestClient, line: Compared, judge: Judge) -> None:
    settings = {"fewest_pairs": 1, "fewest_cases": 0, "model_id": OPEN_TEACHER_ID}
    assert client.put(f"{URL}/settings", json=settings).status_code == 204
    assert ok(client.get(URL))["settings"] == settings
    wrong = client.put(f"{URL}/settings", json={**settings, "fewest_pairs": 0})
    assert wrong.status_code == 422
    unknown = client.put(f"{URL}/settings", json={**settings, "model_id": "nobody"})
    assert unknown.status_code in (404, 409, 422)

    line.dataset(*said(line, DAYS), name="Newer")
    assert ok(client.get(URL))["is_old"]
    run = ok(client.post(f"{URL}/counts", json={"compare_answers": True}), 202)
    assert run["kind"] == "map_lines"
    jobs.wait(run["id"])
    found = ok(client.get(URL))
    assert (found["conflicts"], found["is_old"], found["pairs"]) == (1, False, 3)
    [conflict] = ok(client.get(f"{URL}/conflicts"))["items"]
    assert conflict["term"] == "excess"
    assert conflict["first"]["answer"] == "You have 14 days."
    assert conflict["second"]["question"].endswith("Until when can I report the excess?")
    right = client.post(f"{URL}/conflicts/{conflict['id']}/both-right")
    assert right.status_code == 204
    assert ok(client.get(f"{URL}/conflicts"))["items"] == []


def test_answers_are_not_compared_without_a_model(client: TestClient, line: Compared) -> None:
    refused = client.post(f"{URL}/counts", json={"compare_answers": True})
    assert (refused.status_code, refused.json()["code"]) == (422, "curation.no_map_model")


def test_a_term_that_is_not_needed_and_a_new_test_case(client: TestClient, line: Compared) -> None:
    rider = line.terms["rider"]
    assert client.put(f"{URL}/terms/{rider}", json={"needed": False}).status_code == 204
    assert [it[0] for it in terms(client)] == ["excess", "office"]
    assert [it[0] for it in terms(client, not_needed=True)] == ["rider"]
    case = {
        "term_id": rider,
        "test_set_id": TEST_SET,
        "question": "What does a rider change?",
        "reference": "The contract.",
    }
    assert client.post(f"{URL}/cases", json=case).status_code == 204
    added = list(line.evaluation.sourced.values())[-1]
    assert (added.question, added.reference) == (case["question"], case["reference"])
    refused = client.post(f"{URL}/cases", json={**case, "test_set_id": rider})
    assert refused.status_code == 404


def test_a_comparison_from_the_plan_to_the_switch(client: TestClient, line: Compared) -> None:
    plan = ok(client.get(f"{URL}/trial-plan"))
    assert (plan["problem"], plan["thin_terms"], plan["test_cases"]) == (None, 2, 200)
    assert plan["run_name"] and plan["dataset"]["name"] == "Sample pairs"
    refused = client.put(f"{URL}/switch", json={"on": True})
    assert (refused.status_code, refused.json()["code"]) == (409, "curation.map_not_proven")
    assert client.post(f"{URL}/pairs", json={"passages": 2}).status_code == 409

    line.trial_id = ok(client.post(f"{URL}/trials", json={"passages": 4}), 202)["id"]
    line.tick()
    [trial] = ok(client.get(f"{URL}/trials"))
    assert (trial["state"], trial["step"], trial["verdict"]) == ("running", "training", None)
    assert [it["passage_count"] for it in trial["sides"]] == [4, 4]
    line.train()
    line.result(180, 150)
    line.tick()
    [trial] = ok(client.get(f"{URL}/trials"))
    assert (trial["state"], trial["verdict"], trial["decision"]) == ("done", "helps", "on")
    assert [(it["side"], it["passed"], it["cases"]) for it in trial["sides"]] == [
        ("with_map", 180, 200),
        ("without_map", 150, 200),
    ]
    assert [(it["name"], it["difference"], it["fixed"]) for it in trial["differences"]] == [
        (None, "better", 30),
        ("Sample: Motor", "better", 30),
    ]
    assert ok(client.get(URL))["uses_map"]
    draft = ok(client.post(f"{URL}/pairs", json={"passages": 2}), 202)["dataset_version_id"]
    assert line.datasets.get_version(draft).row_count == 10
    assert client.put(f"{URL}/switch", json={"on": False}).status_code == 204
    assert not ok(client.get(URL))["uses_map"]


def test_somebody_can_stop_a_comparison(client: TestClient, line: Compared) -> None:
    trial_id = ok(client.post(f"{URL}/trials", json={}), 202)["id"]
    busy = client.post(f"{URL}/trials", json={})
    assert (busy.status_code, busy.json()["code"]) == (409, "curation.map_trial_busy")
    assert client.post(f"{URL}/trials/{trial_id}/cancel").status_code == 204
    [trial] = ok(client.get(f"{URL}/trials"))
    assert trial["state"] == "cancelled" and "stopped it" in trial["reason"]


def test_a_line_that_is_deleted_takes_all_of_this_with_it(
    client: TestClient, line: Compared, judge: Judge
) -> None:
    here = CurationOfAProject(line.service.chunks)
    line.start()
    assert [it.reason for it in here.blockers(LINE, LineAction.DELETE)] == [
        "A comparison of the concept map has not ended."
    ]
    assert len(here.project_blockers(PROJECT, LineAction.DELETE)) == 1
    line.service.trials.cancel(LINE, line.trial_id)
    assert here.blockers(LINE, LineAction.DELETE) == []
    assert [(it.kind, it.count) for it in here.holdings(LINE)] == [
        ("comparisons of the concept map", 1)
    ]
    line.service.lines.mark(LINE, line.terms["rider"], needed=False)
    here.delete_line(LINE)
    here.delete_line(LINE)
    assert here.holdings(LINE) == []
    assert logged()[0].action == "curation.map_line_deleted"
    found = ok(client.get(URL))
    assert (found["counted_at"], found["thin_terms"]) == (None, 0)
    assert len(terms(client)) == 3


def test_what_was_said_about_a_term_goes_with_the_term(
    service: CurationService, add: AddDocument, line: Compared
) -> None:
    here = service.concept_map
    rider, excess = line.terms["rider"], line.terms["excess"]
    service.lines.mark(LINE, rider, needed=False)
    here.merge(PROJECT, rider, excess)
    names = {it.term.label: it.not_needed for it in service.lines.view(LINE).terms}
    assert names == {"excess": False, "office": False}
