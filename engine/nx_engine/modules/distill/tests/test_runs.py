"""Start, look at and cancel a distillation. The steps themselves have their own tests."""

from __future__ import annotations

import time

from nx_engine.contracts.cost import BudgetScope
from nx_engine.contracts.distill import load_distil_file
from nx_engine.core import events
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID

from .conftest import Bench, Make
from .stand_ins import HOSTED_ID

FILE = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID}


def test_the_screen_and_the_api_give_the_same_file(bench: Bench, choices: Make) -> None:
    """The run file says everything: whoever starts it again gets the same run."""
    body = choices(use_prompts=150, answers_per_prompt=2, seed=7)
    plan = bench.plan(body)
    run = bench.start(body)
    text = bench.client.get(f"{bench.api}/runs/{run['id']}/file").text
    assert text == plan["run_file"]
    bench.post(f"/runs/{run['id']}/cancel")

    again = bench.post("/runs/from-file", {**FILE, "run_file": text}, status=201)
    assert bench.client.get(f"{bench.api}/runs/{again['id']}/file").text == text
    assert again["id"] != run["id"]
    spec = load_distil_file(text)
    assert spec.distillation.prompts.use == 150
    assert spec.distillation.answers_per_prompt == 2
    assert spec.distillation.temperature == 0.7, "several answers have to differ"
    assert spec.run.seed == 7


def test_a_file_from_another_computer_finds_the_same_prompts(bench: Bench, choices: Make) -> None:
    """The ID of the set is another one there. Its digest is the same."""
    text = bench.plan(choices())["run_file"]
    old_id = load_distil_file(text).distillation.prompts.set_id
    moved = text.replace(old_id, "01900000-0000-7000-8000-0000000000ff")
    assert bench.post("/runs/from-file", {**FILE, "run_file": moved}, status=201)

    other = text.replace(load_distil_file(text).distillation.prompts.digest, "e" * 64)
    refused = bench.post("/runs/from-file", {**FILE, "run_file": other}, status=404)
    assert refused["code"] == "distill.prompt_set_not_found"


def test_a_start_is_recorded_and_tells_the_screens(bench: Bench, choices: Make) -> None:
    bench.evaluation.finish_at_once = False
    seen: list[events.Event] = []
    stop = events.subscribe("distill.run.changed", seen.extend)
    run = bench.start(choices())
    until = time.monotonic() + 60
    while not seen and time.monotonic() < until:
        time.sleep(0.01)
    stop()
    assert (run["state"], run["step"], run["prompts"]) == ("running", "test", 200)
    assert seen[0].data["run_id"] == run["id"]
    entry = bench.security.audit.entries[-1]
    assert (entry.action, entry.object_id) == ("distill.run_started", run["id"])
    assert entry.details["budget"] == "25.00 USD"
    assert bench.get("/runs", line_id=CLAIMS_LINE_ID) == [run]


def test_the_budget_limits_every_call_of_the_teacher(bench: Bench, choices: Make) -> None:
    """The ledger holds the rest of the budget, after the training was set aside."""
    bench.catalogue.approve(HOSTED_ID)
    run = bench.start(choices(teacher_id=HOSTED_ID))
    ((budget, _),) = bench.cost.budgets(BudgetScope.JOB, run["id"])
    assert budget.limit.micros == 23_000_000

    free = bench.start(choices(prompts=150))
    assert not bench.cost.budgets(BudgetScope.JOB, free["id"]), "nothing to pay for here"


def test_the_same_choices_do_not_run_twice_at_once(bench: Bench, choices: Make) -> None:
    body = choices()
    first = bench.start(body)
    plan = bench.plan(body)
    refused = bench.post("/runs", {"choices": body, "confirmed": plan["digest"]}, status=409)
    assert refused["code"] == "distill.already_running"
    bench.post(f"/runs/{first['id']}/cancel")
    assert bench.start(body)["id"] != first["id"]


def test_a_plan_that_changed_after_it_was_shown_starts_nothing(bench: Bench, choices: Make) -> None:
    body = choices()
    old = bench.plan(body)["digest"]
    refused = bench.post("/runs", {"choices": body | {"seed": 1}, "confirmed": old}, status=409)
    assert refused["code"] == "distill.plan_conflict"
    assert bench.get("/runs", line_id=CLAIMS_LINE_ID) == []


def test_a_line_of_another_project_is_refused(bench: Bench, choices: Make) -> None:
    body = choices()
    refused = bench.post(
        "/runs",
        {"choices": body | {"project_id": SERVICE_PROJECT_ID}, "confirmed": "x"},
        status=422,
    )
    assert refused["code"] == "distill.line_of_another_project"


def test_cancel_once(bench: Bench, choices: Make) -> None:
    run = bench.start(choices())
    cancelled = bench.post(f"/runs/{run['id']}/cancel")
    assert (cancelled["state"], cancelled["code"]) == ("cancelled", "cancelled")
    assert cancelled["ended_at"]
    assert bench.security.audit.actions()[-1] == "distill.run_cancelled"
    refused = bench.post(f"/runs/{run['id']}/cancel", status=409)
    assert refused["code"] == "distill.run_state"


def test_a_wrong_file_is_refused_with_its_fields(bench: Bench) -> None:
    refused = bench.post("/runs/from-file", {**FILE, "run_file": "schema: nx.run/v1\n"}, status=422)
    assert "distillation" in str(refused)
