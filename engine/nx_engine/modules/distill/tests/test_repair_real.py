"""E13.6 with nothing made up but the models and the claims: a version of our own as the teacher,
general skills that get lost, and the repair. #118, "Path test with tiny models".

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist -s

`tests/acceptance/scenario_08/real_app.py` says what the folder is.

The student has one "general skill" before any tuning: it answers everything with "(A)", and passes
the general cases whose answer that is. Learning claims takes it away, and the repair brings it
back. So the numbers show that the path works, and say nothing about any real model.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.compute import PackKind
from nx_engine.contracts.registry import Registry, VersionStatus
from nx_engine.core import registry

sys.path.insert(0, str(Path(__file__).parents[5] / "tests" / "acceptance" / "scenario_08"))
real: Any = importlib.import_module("real_app")

PARTS = frozenset({"datasets", "distill", "evaluation", "training", "serving"})
PROMPTS = Path(__file__).parents[1] / "general_prompts" / "prompts.json"

pytestmark = [
    pytest.mark.skipif(not real.CAN_RUN, reason=real.WHY_NOT),
    pytest.mark.timeout(2_400),
]


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Any]:
    with real.running(tmp_path, PARTS) as found:
        yield found


def distil(app: Any, ids: dict[str, str], **choices: Any) -> dict[str, Any]:
    """From the plan to the end, with a person who says yes to every decision."""
    settings = {
        "epochs": 3,
        "learning_rate": 0.01,  # A tiny model has to learn everything.
        "batch_size": 8,
        "gradient_accumulation": 1,
        "gradient_checkpointing": False,
    }
    body = {
        "project_id": ids["project_id"],
        "line_id": ids["line_id"],
        "budget": {"amount": "5.00", "currency": "USD"},
        "longest_answer": 32,
        "settings": settings | choices.pop("settings", {}),
    } | choices
    plan = app.call("POST", "/distill/plan", json=body)
    assert plan["can_start"], plan["problems"]
    print(*plan["warnings"], sep="\n")
    started = app.call("POST", "/distill/runs", json={"choices": body, "confirmed": plan["digest"]})
    path = f"/distill/runs/{started['id']}"

    def ended() -> dict[str, Any] | None:
        run: dict[str, Any] = app.call("GET", path)
        if run["state"] == "paused" and run["code"] == "registry.gate_open":
            app.approve_all(ids["project_id"])
            return None
        assert run["state"] not in ("paused", "failed", "cancelled"), run
        return run if run["state"] == "succeeded" else None

    return app.until(ended, 1_200) | {"path": path}  # type: ignore[no-any-return]


def test_a_repair_with_tiny_models(app: Any) -> None:
    app.install(PackKind.TRAINER)
    app.install(PackKind.MODEL_SERVER)
    large = app.tiny_model("SAMPLE Large", 2)
    app.make("SAMPLE Small", 1)
    app.teach("SAMPLE Small", "(A)", PROMPTS)
    small = app.bring(app.place / "SAMPLE Small")
    ids = app.line()
    line_id = ids["line_id"]
    app.test_set(line_id)

    # 1. Our own version is in the list of teachers, and teaches a student with another base model.
    own = app.train(ids, large)
    query = {"project_id": ids["project_id"], "line_id": line_id}
    teachers = app.call("GET", "/distill/options", params=query)["teachers"]
    assert (own, "tuned", None) in {(it["id"], it["kind"], it["blocked_reason"]) for it in teachers}
    from_dataset = {"line_id": line_id, "name": "SAMPLE Claims", "version_id": ids["dataset_id"]}
    prompts = app.call("POST", "/distill/prompt-sets/from-dataset", json=from_dataset)
    first = distil(
        app,
        ids,
        name="SAMPLE Distillation",
        teacher_id=own,
        student_id=small,
        prompt_set_id=prompts["id"],
        compare_with_ordinary=False,
        settings={"max_length": 160},
    )
    view = app.call("GET", f"{first['path']}/report")
    print(view["report"]["headline"], view["report"]["detail"])
    print(view["general"]["headline"])
    versions = registry.get(Registry)
    student = versions.get(first["version_id"])
    assert student.base.model_id == small
    assert [it.model_id for it in student.teachers] == [own]
    assert view["general"]["is_lost"] is True
    assert view["can_repair"] is True

    # 2. The model from before any tuning brings back what it could do.
    offer = app.call("GET", f"{first['path']}/repair")
    assert (offer["problem"], offer["teacher_id"]) == (None, small)
    general = app.call("POST", "/distill/prompt-sets/general", json={"line_id": line_id})
    second = distil(
        app,
        ids,
        name="SAMPLE Repair",
        repairs_run_id=first["id"],
        teacher_id=small,
        student_id=small,
        prompt_set_id=general["id"],
        expert_version_id=offer["expert_version_id"],
        every_expert_row=True,
        compare_with_ordinary=False,
        settings={"max_length": 1024, "epochs": 1, "learning_rate": 0.003},
    )
    view = app.call("GET", f"{second['path']}/report")
    repair = view["repair"]
    print(repair["headline"], repair["detail"], repair["next_step"], sep="\n")
    print(repair["general"]["headline"], repair["rules"])
    assert view["report"] is None
    assert repair["is_final"] is True
    assert set(repair["task"]["scores"]) == {"before_tuning", "distilled", "repaired"}
    assert set(repair["general"]["whole"]["scores"]) == {"before_tuning", "distilled", "repaired"}
    assert repair["general"]["whole"]["repair_did"] == "better"
    assert set(repair["rules"]) == {"distilled", "repaired"}

    # 3. It went on from the student, both versions are there, and nobody chose one of them.
    repaired = versions.get(second["version_id"])
    assert repaired.parent_version_id == student.id
    assert repaired.base.model_id == small
    statuses = {it.status for it in versions.list_versions(line_id=line_id).items}
    assert statuses == {VersionStatus.CANDIDATE}
