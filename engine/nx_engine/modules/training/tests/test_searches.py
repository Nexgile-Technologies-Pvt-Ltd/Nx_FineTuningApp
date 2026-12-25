"""A search with real worker processes, made-up numbers and a made-up price."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from nx_engine.contracts.cost import Budget, BudgetScope, Spending
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.pricing import GpuUsage, Money
from nx_engine.contracts.projects import LineAction, Outcome, StageState
from nx_engine.contracts.projects import Stage as LineStage
from nx_engine.contracts.training import RUN_FINISHED, Training
from nx_engine.core import artifacts, events, registry
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..line import RUN_FILES, TrainingOfALine
from ..locks import files_in, read_file
from ..searches import Searches
from ..service import service
from .conftest import Lab
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]
RATE = "stages[0].settings.learning_rate"
TRIAL_S = 377
"""How long each run of the stand-in for the worker says that it took."""


@pytest.fixture
def wish(choices: Make) -> Make:
    """What the search screen sends."""

    def make(**changes: Any) -> dict[str, Any]:
        launch = choices(TINY_ID, name="Sample search") | changes.pop("launch", {})
        return {
            "launch": launch,
            "ranges": [
                {"field": RATE, "low": 2e-5, "high": 5e-4},
                {"field": "adapter.rank", "low": 8, "high": 32},
            ],
            "hours": 10,
            "most_trials": 6,
        } | changes

    return make


def start(lab: Lab, body: dict[str, Any]) -> dict[str, Any]:
    plan = lab.post("/searches/plan", body)
    assert plan["can_start"], plan["problems"]
    found: dict[str, Any] = lab.post(
        "/searches", {"choices": body, "confirmed": plan["digest"]}, status=201
    )
    return found


def follow(lab: Lab, search_id: str, until: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """Looks at the search again and again, as the watcher of the engine does."""
    end = time.monotonic() + 60
    while time.monotonic() < end:
        service().searches.look_after()
        now: dict[str, Any] = lab.get(f"/searches/{search_id}")
        if until(now):
            return now
        time.sleep(0.02)
    raise AssertionError(f"the search is still {now['state']}: {now}")


def finish(lab: Lab, search_id: str) -> dict[str, Any]:
    return follow(lab, search_id, lambda now: now["state"] not in ("running", "queued"))


def values(found: dict[str, Any]) -> list[dict[str, Any]]:
    return [one["values"] for one in found["table"]]


def problems(lab: Lab, body: dict[str, Any]) -> list[str]:
    plan = lab.post("/searches/plan", body)
    assert plan["can_start"] is not bool(plan["problems"])
    return [one["code"] for one in plan["problems"]]


# The budget


def test_a_search_stays_inside_its_limit_of_money(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (400, 400_000)  # So a second costs 1,000 millionths of a dollar.
    body = wish(most_micros="1000000")
    plan = lab.post("/searches/plan", body)
    assert (plan["limit_seconds"], plan["limited_by"]) == (1000, "money")
    assert (plan["limit_micros"], plan["currency"]) == ("1000000", "USD")
    assert plan["trials_at_least"] == 2
    assert any("enough for 2 trials" in text for text in plan["warnings"])

    done = finish(lab, start(lab, body)["id"])
    assert (done["state"], done["code"]) == ("succeeded", "budget")
    assert len(done["table"]) == 2, "a third one would take longer than what is left"
    assert done["used_seconds"] == 2 * TRIAL_S
    assert int(done["used_micros"]) == 2 * TRIAL_S * 1000 <= 1_000_000
    paid = [entry.entry.usage for entry in lab.cost.entries().items]
    assert paid == [GpuUsage(1, TRIAL_S)] * 2, "the ledger counts the same time"


def test_a_trial_that_is_slower_than_planned_ends_at_the_limit(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (100, 100_000)
    done = finish(lab, start(lab, wish(hours=250 / 3600))["id"])
    [only] = done["table"]
    assert only["code"] == "time_limit"
    assert only["steps"] < only["total_steps"]
    assert done["used_seconds"] <= 250
    assert (done["state"], done["code"]) == ("succeeded", "budget")
    assert "enough for only one trial" in done["reason"]


def test_the_price_can_rise_during_a_search(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (400, 400_000)
    search = start(lab, wish(most_micros="1600000"))
    lab.compute.planned = (400, 1_600_000)
    done = finish(lab, search["id"])
    first, second = done["table"]
    assert first["used_seconds"] == TRIAL_S
    # 1.223 dollars are left, and a second costs 4,000 millionths now.
    assert second["used_seconds"] <= (1_600_000 - TRIAL_S * 1000) // 4000
    assert int(done["used_micros"]) <= 1_600_000


def limit(lab: Lab, dollars: str, reason: str = "") -> None:
    lab.cost.set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=CLAIMS_PROJECT_ID,
            spending=Spending.TRAINING,
            limit=Money.from_decimal(dollars, "USD"),
        ),
        reason=reason,
    )


def test_a_search_waits_when_the_budget_of_the_project_is_used_up(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (400, 400_000)
    limit(lab, "0.50")
    body = wish()
    plan = lab.post("/searches/plan", body)
    assert any("budget of the project is smaller" in text for text in plan["warnings"])
    search = start(lab, body)
    limit(lab, "0.01", reason="Sample: other work used the rest")
    done = finish(lab, search["id"])
    assert (done["state"], done["code"]) == ("paused", "no_money")
    assert "Sample budget" in done["reason"]
    assert done["next_step"]
    assert [one["state"] for one in done["table"]] == ["succeeded"], "it was already paid for"

    limit(lab, "50", reason="Sample: more money")
    lab.post(f"/searches/{done['id']}/resume")
    assert finish(lab, done["id"])["code"] == "all_trials"

    limit(lab, "0.01", reason="Sample: nothing left")
    assert len(problems(lab, body)) == 1


def test_a_budget_for_one_trial_makes_no_sense(lab: Lab, wish: Make) -> None:
    # The stand-in for `compute` says that a run takes an hour at most.
    [problem] = lab.post("/searches/plan", wish(hours=1.9))["problems"]
    assert problem["code"] == "training.search_too_small"
    assert "a search with one trial makes no sense" in problem["detail"]
    assert "at least 2.0 hours" in problem["next_step"]
    assert problems(lab, wish(hours=2)) == []


def test_money_needs_a_price(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (3600, None)
    assert problems(lab, wish(most_micros="5000000")) == ["training.search_price_unknown"]
    assert problems(lab, wish()) == [], "the limit of time still holds"


# Only validation rows


def dataset(lab: Lab, **rows: int) -> str:
    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample splits")
    lab.datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="user", content=f"Sample {split} question {number}?"),
                    Message(role="assistant", content=f"Sample {split} answer {number}."),
                ),
                origin=RowOrigin.PERSON,
                split=Split(split),
            )
            for split, count in rows.items()
            for number in range(count)
        ],
    )
    return lab.datasets.freeze(draft.id).id


def on(version_id: str) -> dict[str, Any]:
    return {"stages": [{"method": "sft", "dataset_version_id": version_id}]}


def test_trials_never_see_the_rows_of_a_test_set(lab: Lab, wish: Make) -> None:
    body = wish(launch=on(dataset(lab, train=30, validation=5, test=5)), most_trials=2)
    done = finish(lab, start(lab, body)["id"])
    assert len(done["table"]) == 2
    for one in done["table"]:
        folder = service().folder(one["run_id"])
        files = service().files_of_project(CLAIMS_PROJECT_ID)
        texts = [
            read_file(files, path).decode()
            for path in files_in(folder.data)
            if path.suffix == ".jsonl"
        ]
        assert len(texts) == 2, "the rows to train on, and those to check with"
        assert any("Sample validation question" in text for text in texts)
        assert not any("Sample test" in text for text in texts)
        assert one["loss"] is not None


def test_without_validation_rows_there_is_nothing_to_compare(lab: Lab, wish: Make) -> None:
    body = wish(launch=on(dataset(lab, train=30, test=5)))
    [problem] = lab.post("/searches/plan", body)["problems"]
    assert problem["code"] == "training.search_needs_validation"
    assert "a test set are never used for that" in problem["detail"]
    answer = lab.post("/searches", {"choices": body, "confirmed": "sha256:0"}, status=422)
    assert answer["code"] == "training.search_needs_validation"


# Pause and resume


def test_a_paused_search_goes_on_with_the_same_trials(lab: Lab, wish: Make) -> None:
    through = finish(lab, start(lab, wish(most_trials=4))["id"])

    lab.compute.speed = 200.0
    search = start(lab, wish(most_trials=4))
    follow(lab, search["id"], lambda now: len(now["table"]) == 2 and now["table"][1]["steps"] > 20)
    paused = lab.post(f"/searches/{search['id']}/pause")
    assert paused["state"] == "paused"
    assert paused["next_step"] == "Resume it to go on where it stopped."
    now = follow(lab, search["id"], lambda now: now["table"][1]["state"] == "paused")
    assert len(now["table"]) == 2
    before = now["table"][1]
    code = lab.post(f"/searches/{search['id']}/pause", status=409)["code"]
    assert code == "training.wrong_state"

    # The engine was closed in between.
    lab.compute.speed = 100_000.0
    again = Searches(service())
    assert again.look_after() is False, "nothing is open"
    lab.post(f"/searches/{search['id']}/resume")
    done = finish(lab, search["id"])
    assert (done["state"], done["code"]) == ("succeeded", "all_trials")
    assert done["table"][1]["run_id"] == before["run_id"]
    assert values(done) == values(through)
    # A weak trial is stopped at the step where the search looks next, which depends on time.
    steady = [
        n for n, one in enumerate(done["table"]) if not one["weak"] | through["table"][n]["weak"]
    ]
    assert len(steady) >= 2, (done["table"], through["table"])
    assert [done["table"][n]["loss"] for n in steady] == [
        through["table"][n]["loss"] for n in steady
    ]


def test_a_search_goes_on_after_a_restart_of_the_engine(lab: Lab, wish: Make) -> None:
    search = start(lab, wish(most_trials=2))
    lab.wait(search["table"][0]["run_id"])
    fresh = Searches(service())
    assert fresh.look_after() is True
    assert len(fresh.state(search["id"]).trials) == 2
    finish(lab, search["id"])


def test_a_trial_that_waits_for_its_turn_is_tried_again_later(lab: Lab, wish: Make) -> None:
    lab.compute.speed = 20.0
    other = start(lab, wish(launch={"name": "Sample search before"}))
    search = start(lab, wish(most_trials=2))
    [waits] = search["table"]
    assert waits["state"] == "queued"
    assert lab.post(f"/searches/{search['id']}/pause")["table"] == []
    lab.compute.speed = 100_000.0
    lab.post(f"/searches/{other['id']}/cancel")
    follow(lab, other["id"], lambda now: now["table"][0]["state"] == "cancelled")
    lab.post(f"/searches/{search['id']}/resume")
    done = finish(lab, search["id"])
    assert [one["number"] for one in done["table"]] == [1, 2]
    assert done["table"][0]["values"] == waits["values"]


def test_cancel_keeps_the_best_trial_so_far(lab: Lab, wish: Make) -> None:
    lab.compute.speed = 400.0
    search = start(lab, wish())
    follow(lab, search["id"], lambda now: len(now["table"]) == 2 and now["table"][1]["steps"] > 5)
    done = lab.post(f"/searches/{search['id']}/cancel")
    assert (done["state"], done["code"]) == ("cancelled", "cancelled")
    done = follow(lab, search["id"], lambda now: now["table"][1]["state"] == "cancelled")
    assert done["best_run_id"] == done["table"][0]["run_id"]
    assert done["table"][0]["has_files"]
    lab.post(f"/searches/{search['id']}/resume", status=409)


def test_a_trial_cannot_be_steered_alone(lab: Lab, wish: Make) -> None:
    lab.compute.speed = 200.0
    search = start(lab, wish())
    run_id = search["table"][0]["run_id"]
    assert lab.get(f"/runs/{run_id}")["search_id"] == search["id"]
    for verb in ("pause", "resume", "cancel"):
        answer = lab.post(f"/runs/{run_id}/{verb}", status=409)
        assert "trial of a search" in answer["detail"]
    lab.post(f"/searches/{search['id']}/cancel")


# What the results say


def test_a_weak_trial_ends_early(lab: Lab, wish: Make) -> None:
    lab.compute.speed = 200.0
    done = finish(lab, start(lab, wish(most_trials=6))["id"])
    weak = [one for one in done["table"] if one["weak"]]
    assert weak
    for one in weak:
        assert one["state"] == "cancelled"
        assert one["steps"] < one["total_steps"]
        assert one["loss"] > done["best_loss"]
        assert one["number"] > 3, "there is nothing to compare the first ones with"
        assert one["run_id"] != done["best_run_id"]
        assert one["used_seconds"] < TRIAL_S


def test_the_best_settings_can_be_tried_with_a_second_seed(lab: Lab, wish: Make) -> None:
    done = finish(lab, start(lab, wish(most_trials=5))["id"])
    losses = {one["run_id"]: one["loss"] for one in done["table"]}
    assert losses[done["best_run_id"]] == min(losses.values()) == done["best_loss"]
    spread = done["spread"]
    assert spread["lowest"] == done["best_loss"]
    assert spread["seeds"] == [done["best_loss"]]
    assert spread["next_step"] == "Try the best settings again with another seed."
    assert done["can_try_second_seed"]

    lab.post(f"/searches/{done['id']}/second-seed")
    more = finish(lab, done["id"])
    assert len(more["table"]) == 6
    [best] = [one for one in done["table"] if one["run_id"] == done["best_run_id"]]
    assert more["table"][-1]["values"] == best["values"]
    assert more["table"][-1]["seed"] == 43
    assert len(more["spread"]["seeds"]) == 2
    assert "With 2 seeds" in more["spread"]["detail"]
    settings = lab.get(f"/runs/{more['best_run_id']}/settings")
    assert settings["parts"][0]["settings"]["learning_rate"] == best["values"][RATE]


def test_a_second_seed_needs_room_in_the_budget(lab: Lab, wish: Make) -> None:
    lab.compute.planned = (400, 400_000)
    done = finish(lab, start(lab, wish(hours=1000 / 3600))["id"])
    assert done["code"] == "budget"
    assert not done["can_try_second_seed"]
    answer = lab.post(f"/searches/{done['id']}/second-seed", status=409)
    assert answer["code"] == "training.search_budget_used"


def test_three_failures_stop_the_search_with_their_cause(lab: Lab, wish: Make) -> None:
    lab.compute.scenarios[TINY_ID] = "out_of_memory"
    done = finish(lab, start(lab, wish(most_trials=20))["id"])
    assert (done["state"], done["code"]) == ("failed", "only_failures")
    assert len(done["table"]) == 3
    assert done["reason"].startswith("The last 3 trials failed for the same reason. ")
    assert done["table"][0]["reason"] in done["reason"]
    assert done["next_step"] == done["table"][-1]["next_step"]
    assert done["best_run_id"] is None
    assert done["spread"] is None


def test_only_the_best_trials_keep_their_files(lab: Lab, wish: Make) -> None:
    done = finish(lab, start(lab, wish(most_trials=9))["id"])
    order = sorted(done["table"], key=lambda one: one["loss"])
    assert {one["run_id"] for one in done["table"] if one["has_files"]} == {
        one["run_id"] for one in order[:3]
    }
    for one in done["table"]:
        folder, files = service().folder(one["run_id"]), service().row(one["run_id"]).result_files
        assert folder.checkpoints.exists() is folder.adapter.exists() is one["has_files"]
        assert bool(files) is one["has_files"]
        assert folder.events.is_file(), "the charts still work"
        assert lab.get(f"/runs/{one['run_id']}/settings")
        for file in files:
            uses = artifacts.users(file["digest"].removeprefix("sha256:"))
            assert (RUN_FILES, one["run_id"]) in [(u.object_type, u.object_id) for u in uses]


def test_under_a_legal_hold_every_trial_keeps_its_files(lab: Lab, wish: Make) -> None:
    """ADM-10: a file does not come back, and the database guards only the rows."""
    lab.security.retention.holds[CLAIMS_PROJECT_ID] = CLAIMS_PROJECT_ID
    done = finish(lab, start(lab, wish(most_trials=5))["id"])
    assert len(done["table"]) == 5
    for one in done["table"]:
        assert one["has_files"]
        assert service().folder(one["run_id"]).checkpoints.exists()


# The other modules


def test_trials_stay_out_of_the_way_of_other_modules(lab: Lab, wish: Make) -> None:
    told: list[object] = []
    stop = events.subscribe(RUN_FINISHED, told.append)
    try:
        search = start(lab, wish(most_trials=2))
        line = TrainingOfALine(
            lambda line_id: service().rows(line_id=line_id, with_trials=True), service().folder
        )
        assert line.stage_status(CLAIMS_LINE_ID, LineStage.TRAIN).state is StageState.RUNNING
        assert line.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
        done = finish(lab, search["id"])
    finally:
        stop()
    assert told == []
    assert registry.get(Training).list_runs(CLAIMS_LINE_ID) == []
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == []
    assert line.stage_status(CLAIMS_LINE_ID, LineStage.TRAIN).state is StageState.NOT_STARTED
    [listed] = lab.get("/searches", line_id=CLAIMS_LINE_ID)
    assert listed["id"] == search["id"]
    mine = [entry.event for entry in lab.projects.entries if entry.event.run_id == search["id"]]
    assert [event.outcome for event in mine] == [Outcome.STARTED, Outcome.SUCCEEDED]
    assert len(lab.projects.entries) == 2

    folders = [service().folder(one["run_id"]).path for one in done["table"]]
    line.delete_line(CLAIMS_LINE_ID)
    assert not any(folder.exists() for folder in folders)
    assert lab.get("/searches", line_id=CLAIMS_LINE_ID) == []


def test_every_step_is_in_the_activity_log(lab: Lab, wish: Make) -> None:
    lab.compute.speed = 200.0
    search = start(lab, wish(most_trials=2))
    lab.post(f"/searches/{search['id']}/pause")
    follow(lab, search["id"], lambda now: now["table"][0]["state"] == "paused")
    lab.compute.speed = 100_000.0
    lab.post(f"/searches/{search['id']}/resume")
    finish(lab, search["id"])
    logged = [e.action for e in lab.security.audit.entries if e.object_id == search["id"]]
    assert logged == [
        "training.search_started",
        "training.search_paused",
        "training.search_resumed",
        "training.search_ended",
    ]


# What cannot start


@pytest.mark.parametrize(
    ("field", "low", "high", "code"),
    [
        ("stages[0].settings.beta", 0.1, 0.2, "training.search_unknown_setting"),
        ("stages[7].settings.epochs", 1, 2, "training.search_unknown_setting"),
        (RATE, 1e-5, 0.5, "training.search_outside_the_safe_range"),
        ("adapter.dropout", 0, 7, "training.search_impossible_value"),
    ],
)
def test_a_search_changes_only_known_settings_in_their_safe_range(
    lab: Lab, wish: Make, field: str, low: float, high: float, code: str
) -> None:
    body = wish(ranges=[{"field": field, "low": low, "high": high}])
    assert problems(lab, body) == [code]


def test_the_plan_has_to_be_confirmed(lab: Lab, wish: Make) -> None:
    body = wish()
    plan = lab.post("/searches/plan", body)
    answer = lab.post(
        "/searches",
        {"choices": body | {"most_trials": 7}, "confirmed": plan["digest"]},
        status=409,
    )
    assert answer["code"] == "training.plan_conflict"
    assert lab.get("/searches", line_id=CLAIMS_LINE_ID) == []


def test_the_suggested_ranges_can_be_used_as_they_are(lab: Lab, wish: Make) -> None:
    body = wish()
    launch = body["launch"]
    offered = lab.post(
        "/searches/settings",
        {
            "project_id": launch["project_id"],
            "line_id": launch["line_id"],
            "dataset_version_id": launch["stages"][0]["dataset_version_id"],
            "model_ids": [TINY_ID],
        },
    )
    assert [one["field"] for one in offered if one["chosen"]] == [RATE, "adapter.rank"]
    assert {"adapter.dropout", "stages[0].settings.epochs"} < {one["field"] for one in offered}
    body["ranges"] = [{name: one[name] for name in ("field", "low", "high")} for one in offered]
    assert problems(lab, body) == []


def test_a_search_that_does_not_exist(lab: Lab) -> None:
    nobody = "01900000-0000-7000-8000-00000000dead"
    answer = lab.client.get(f"{lab.api}/searches/{nobody}")
    assert (answer.status_code, answer.json()["code"]) == (404, "training.search_not_found")
