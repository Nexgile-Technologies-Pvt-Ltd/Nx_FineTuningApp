"""The comparison of the concept map with the real parts of the app: documents, chunks, datasets, trainings,
the registry and the tests (CUR-13).

The models and the program that trains are stand-ins, see `live.py`. So this shows that the way works, from the
map to the switch. The scores are made up, and say nothing about whether a map helps.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.training import Training
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.modules.curation.service import CurationService

from .live import Engine, answer, running

EXCESS = [
    f"SAMPLE rule {number}. The excess for damage of kind {number} is {number * 100} euros, and the "
    "insurer pays the rest of the bill."
    for number in range(1, 9)
]
OFFICE = [
    f"SAMPLE notice {number}. The office on floor {number} opens at {number} o'clock in the morning, "
    "and the caretaker has the keys to all of the rooms."
    for number in range(1, 13)
]
PARKING = [
    f"SAMPLE sign {number}. The parking space {number} is free after {number + 8} o'clock, and nobody has to "
    "pay for it at night."
    for number in range(1, 13)
]


def says(request: GenerateRequest) -> str:
    """The teacher copies a sentence, the check likes everything, and only a model that was trained with the
    map knows the excess."""
    text = request.messages[-1].content
    fields = (request.response_schema or {}).get("properties", {})
    if "pairs" in fields:
        rule = re.findall(r"The (?:excess|office|parking)[^.]*\.", text)[0]
        kind = fields["pairs"]["items"]["properties"]["kind"]["enum"][0]
        question = f"What is the rule here: {rule.rpartition(' ')[0]}?"
        return json.dumps({"pairs": [{"kind": kind, "question": question, "answer": rule}]})
    if "verdict" in fields:
        return json.dumps({"sentence": "", "reason": "It stands there.", "verdict": "supported"})
    if "excess" in text:
        return (
            "It is known." if "with the concept map" in name_of(request.version_id) else "No idea."
        )
    return "It is known." if "office" in text else answer(request)


def name_of(version_id: str | None) -> str:
    """The name of the training that a version came from."""
    if version_id is None:
        return ""
    run_id = registry.get(Registry).get(version_id).run_id
    return registry.get(Training).get_run(run_id).spec.name


class App:
    def __init__(self, engine: Engine) -> None:
        self.http = httpx.Client(
            headers={"Authorization": f"Bearer {engine.token}"}, base_url=engine.url, timeout=60
        )

    def __call__(self, method: str, path: str, body: Any = None, **query: Any) -> Any:
        found = self.http.request(method, f"/api/v1{path}", json=body, params=query)
        assert found.is_success, f"{method} {path}: {found.status_code} {found.text}"
        return found.json() if found.content else None

    def until[T](self, look: Callable[[], T], is_good: Callable[[T], bool], seconds: int = 90) -> T:
        end = time.monotonic() + seconds
        while not is_good(found := look()):
            assert time.monotonic() < end, f"it took too long: {found}"
            time.sleep(0.1)
        return found

    def rest(self) -> None:
        """Wait until no work is left."""
        self.until(lambda: self("GET", "/core/jobs", state="active")["items"], lambda it: not it)

    def finish(self, run: Any) -> None:
        """Wait for a run of `datasets`."""
        look = partial(self, "GET", f"/datasets/runs/{run['id']}")
        ended = self.until(look, lambda it: it["state"] not in ("queued", "running"))
        assert ended["state"] == "succeeded", ended

    def decide(self, project_id: str) -> int:
        """Say yes to everything that waits for a person."""
        waiting = self("GET", "/registry/gates", project_id=project_id, state="open")["items"]
        for it in waiting:
            seen = self("GET", f"/registry/gates/{it['id']}")["seen"]
            yes = {"seen": seen, "approve": True, "reason": "SAMPLE: a test looked at it."}
            self("POST", f"/registry/gates/{it['id']}/decision", yes)
        return len(waiting)

    def upload(self, project_id: str, name: str, texts: list[str]) -> None:
        batch = self("POST", "/sources/uploads", {"project_id": project_id})
        place = f"/sources/uploads/{batch['source_id']}/{batch['batch_id']}"
        sent = self.http.put(
            f"/api/v1{place}/file", params={"path": f"Rules/{name}"}, content="\n\n".join(texts)
        )
        assert sent.status_code == 204, sent.text
        self("POST", f"{place}/finish")
        self.rest()


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    folder: Path = tmp_path_factory.mktemp("engine")
    with running(folder, says=says, real=("curation",)) as engine:
        yield App(engine)


def test_a_comparison_of_the_map_from_the_documents_to_the_switch(app: App) -> None:
    project = app(
        "POST",
        "/projects",
        {"name": "SAMPLE claims", "business_unit": "SAMPLE", "owner_name": "SAMPLE"},
    )["id"]
    here = {"project_id": project}
    line = app(
        "POST",
        f"/projects/{project}/lines",
        {"name": "SAMPLE line", "task_description": "Answers", "owner_name": "SAMPLE"},
    )["id"]

    # Documents, chunks and a map of two terms.
    app.upload(project, "excess.txt", EXCESS)
    app.upload(project, "office.txt", OFFICE)
    app.upload(project, "parking.txt", PARKING)
    [category] = app(
        "POST",
        "/curation/categories",
        here | {"categories": [{"name": "Rules", "description": ""}]},
    )
    app(
        "PUT",
        "/curation/categories/folder-rules",
        here | {"rules": [{"folder": "Rules", "category_id": category["id"]}]},
    )
    app("POST", "/curation/classification/runs", here)
    app.rest()
    cut = {"method": "window", "size": 60, "overlap": 0, "smallest": 0}
    app("POST", "/curation/chunks/runs", here | {"settings": cut})
    app.rest()
    for term in ("excess", "office"):
        app("POST", "/curation/map/terms", here | {"text": term, "definition": "SAMPLE"})

    # Pairs about the office alone, and a first training.
    documents = {
        it["document_name"]: it["document_id"]
        for it in app("GET", "/curation/chunks/items", **here)["items"]
    }
    version = app("POST", "/datasets/versions", here | {"line_id": line, "name": "SAMPLE pairs"})[
        "id"
    ]
    place = f"/datasets/versions/{version}"
    office = {"document_ids": [documents["office.txt"]], "per_passage": 1}
    pairs = {"model_id": OPEN_TEACHER_ID, **office}
    assert app.http.post(f"/api/v1{place}/pairs", json=pairs).status_code == 409
    assert app.decide(project) == 1  # A person has to allow the teacher.
    app.finish(app("POST", f"{place}/pairs", pairs))
    app.finish(app("POST", f"{place}/support", {}))
    app("POST", f"{place}/freeze")
    look = {**here, "line_id": line}
    assert app.http.get("/api/v1/training/options", params=look).status_code == 409
    assert app.decide(project) == 1  # A person has to allow the dataset for training.
    unknown = dict.fromkeys(
        ("narrowness", "facts", "form", "citation", "per_person", "rules"), "unknown"
    )
    app("POST", "/fit/verdicts", {"line_id": line, "answers": unknown})
    app(
        "POST",
        "/fit/overrides",
        {
            "line_id": line,
            "approver": "SAMPLE owner",
            "kind": "other",
            "reason": "SAMPLE data for a test",
            "ends_on": str((datetime.now(UTC) + timedelta(days=7)).date()),
        },
    )
    options = app("GET", "/training/options", **look)
    choices = here | {
        "line_id": line,
        "name": "SAMPLE first training",
        "candidates": [{"model_id": options["suggested"][0]}],
        "stages": [{"dataset_version_id": version}],
        "target_id": options["targets"][0]["id"],
    }
    plan = app("POST", "/training/plan", choices)
    assert plan["can_start"], plan["blocked"]
    confirmed = [it["digest"] for it in plan["candidates"]]
    [first] = app("POST", "/training/launches", {"choices": choices, "confirmed": confirmed})[
        "runs"
    ]
    app.until(
        lambda: app("GET", "/registry/versions", line_id=line)["items"], lambda it: len(it) == 1
    )

    # A test with ten questions about each of the two terms.
    cases = [
        {
            "question": f"SAMPLE {number}: what do you know of the {term}?",
            "reference": "It is known.",
        }
        for term in ("excess", "office")
        for number in range(10)
    ]
    app(
        "POST",
        "/evaluation/test-sets",
        {"line_id": line, "name": "SAMPLE test", "cases": cases},
    )

    # What the map shows, and the comparison.
    mine = f"/curation/map/lines/{line}"
    app("POST", f"{mine}/counts", {})
    app.rest()
    found = {it["name"]: (it["pairs"], it["cases"]) for it in app("GET", f"{mine}/terms")["items"]}
    assert found == {"excess": (0, 10), "office": (12, 10)}
    app("POST", f"{mine}/trials", {"passages": 6})

    def look_again() -> Any:
        cast(
            CurationService, registry.get(Curation)
        ).trials.wake()  # else it looks every 15 seconds
        return app("GET", f"{mine}/trials")[0]

    asked = 0
    while (trial := look_again())["state"] in ("running", "waiting"):
        if trial["state"] == "waiting":
            # It says what it waits for, and goes on after the decisions.
            assert trial["screen_path"].startswith("/registry/gates/"), trial
            asked += app.decide(project)
        time.sleep(0.2)
    assert asked == 2, trial["reason"]
    assert trial["state"] == "done", trial
    with_map, without = trial["sides"]
    assert (with_map["passed"], without["passed"]) == (20, 10)
    assert (trial["verdict"], trial["decision"]) == ("helps", "on")
    assert app("GET", mine)["uses_map"]

    # Both trainings had the same start, seed and number of steps.
    training = registry.get(Training)
    whole = [training.get_run(it["run_id"]).spec for it in (with_map, without)]
    rest: Any = {"name": True, "stages": {"__all__": {"dataset"}}}
    one, other = (it.model_dump(exclude=rest) for it in whole)
    assert one == other
    earlier = training.get_run(first["id"]).spec
    assert (whole[0].seed, whole[0].base_model) == (earlier.seed, earlier.base_model)
    assert whole[0].stages[0].dataset != whole[1].stages[0].dataset

    # Where the map is on, new pairs come from passages about the thin term.
    draft = app("POST", f"{mine}/pairs", {"passages": 2})["dataset_version_id"]
    app.rest()
    rows = app("GET", f"/datasets/versions/{draft}/rows")["items"]
    new = [it for it in rows if "excess" in it["messages"][-1]["content"]]
    assert len(rows) == 14 and len(new) == 2
