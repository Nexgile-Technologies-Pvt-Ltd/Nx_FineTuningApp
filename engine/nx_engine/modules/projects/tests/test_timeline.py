"""Quality, drift, traffic and savings on one time axis, with every change (VIS-13).

The model line of these tests is made up. `live_line.py` says what is planted in it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.monitoring import Monitoring, PointState
from nx_engine.contracts.router import ModelKind, Result
from nx_engine.contracts.security import THE_APP
from nx_engine.core import registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_LARGE
from nx_engine.fakes.router import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.projects.timeline import changes
from nx_engine.modules.projects.timeline.panels import REMOVED

from .live_line import (
    DAY,
    FIRST,
    LAST,
    NEW_JUDGE,
    QUIET_DAY,
    REMOVED_BEFORE,
    SOURCE_ID,
    SWITCH,
    V2,
    V3,
    LiveLine,
)
from .support import real_with_sample_data

SAMPLE_FILE = Path(__file__).parents[5] / "fixtures" / "timeline" / "line.json"
ADDRESS = f"/api/v1/projects/lines/{CLAIMS_LINE_ID}/timeline"


@pytest.fixture
def line() -> LiveLine:
    return LiveLine()


@pytest.fixture
def screen(client: TestClient, line: LiveLine) -> Iterator[TestClient]:
    real_with_sample_data()
    line.provide()
    body = {"baseline": {"model": SAMPLE_LARGE, "path": SAMPLE_DIRECT}}
    assert client.put("/api/v1/projects/home/settings", json=body).status_code == 200
    line.audit.entries.clear()
    yield client


def ask(screen: TestClient, **more: Any) -> dict[str, Any]:
    answer = screen.get(ADDRESS, params={"last_day": "2026-12-24", **more})
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def on(days: list[dict[str, Any]], until: object, **more: object) -> dict[str, Any]:
    text = str(until).replace(" ", "T").replace("+00:00", "Z")
    (found,) = [
        day
        for day in days
        if text in (day.get("until"), day.get("start"))
        and all(day[key] == value for key, value in more.items())
    ]
    return found


# --- The planted story -----------------------------------------------------------------------------


def test_the_planted_drop_comes_after_the_version_change(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()
    found = ask(screen)
    before = on(found["quality"]["days"], SWITCH.replace(hour=0), version_id=V2)
    after = on(found["quality"]["days"], SWITCH.replace(hour=0) + 7 * DAY, version_id=V3)
    assert before["rate"] > 0.8 > after["rate"]
    assert before["size"] == after["size"] == 70, "every point says how many answers it rests on"
    (change,) = [it for it in found["changes"] if it["kind"] == "version"]
    assert (change["title"], change["version_id"]) == ("v3 replaced v2", V3)
    assert change["screen_path"] == f"/registry/versions/{V3}"
    assert change["reason"] == "v3 did better on the test set."


def test_every_kind_of_change_has_its_mark_and_opens_a_page(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()
    found = ask(screen)["changes"]
    assert [(it["kind"], it["title"], it["screen_path"]) for it in found] == [
        (
            "measure",
            "The judge changed from Sample: Judge A to Sample: Judge B.",
            f"/monitoring/lines/{CLAIMS_LINE_ID}/traffic",
        ),
        ("move", "10% of “claims-triage” goes to v3", "/router/moves"),
        ("version", "v3 replaced v2", f"/registry/versions/{V3}"),
        ("policy", "Routing policy 2 replaced 1", "/router/policy"),
        ("documents", "Documents: 12 added, 3 changed", f"/sources/connections/{SOURCE_ID}"),
        ("price", "A new price for sample-large, the baseline", "/pricing"),
    ]
    assert "25.00 USD" in found[-1]["detail"] and "20.00 USD" in found[-1]["detail"]
    assert found[0]["by"] == "The app itself"


def test_two_changes_within_minutes_are_two_changes(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    version, policy = (it for it in ask(screen)["changes"] if it["at"].startswith("2026-11-06T10"))
    assert version["id"] != policy["id"]
    assert (version["kind"], policy["kind"]) == ("version", "policy")


# --- Quality ---------------------------------------------------------------------------------------


def test_a_quiet_day_is_a_gap(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    quiet = on(ask(screen)["quality"]["days"], QUIET_DAY + DAY, version_id=V3)
    assert (quiet["rate"], quiet["size"]) == (None, 0)
    assert quiet["reason"] == "No request came on this day."


def test_a_day_that_nobody_measured_is_a_gap(screen: TestClient, line: LiveLine) -> None:
    line.monitoring.kept_points[CLAIMS_LINE_ID] = []
    line.score(V3, LAST - 4 * DAY, 60, 70)
    line.score(V3, LAST - 1 * DAY, 60, 70)
    days = ask(screen)["quality"]["days"]
    assert [day["size"] for day in days] == [70, 0, 0, 70]
    assert days[1]["reason"] == "Nothing was measured on this day."


def test_another_judge_starts_a_new_group(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    days = [it for it in ask(screen)["quality"]["days"] if it["version_id"] == V2]
    border = NEW_JUDGE.replace(hour=0)
    assert on(days, border - DAY)["group"] == 0
    assert on(days, border)["group"] == 1, "this day was scored by the new judge"
    assert {it["group"] for it in days} == {0, 1}


def test_a_better_version_as_the_new_start_does_not_break_the_line(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()
    line.note(
        LAST - 5 * DAY,
        "monitoring.comparison_started",
        details={"kind": "quality", "reason": "v3 is clearly better than v2.", "cause": "better"},
        actor=THE_APP,
    )
    found = ask(screen)
    assert found["changes"][-1]["title"] == "v3 is clearly better than v2."
    assert {it["group"] for it in found["quality"]["days"]} == {0, 1}


def test_the_very_first_start_is_not_a_change(screen: TestClient, line: LiveLine) -> None:
    line.note(
        LAST - 5 * DAY,
        "monitoring.comparison_started",
        details={"kind": "inputs", "reason": "The first requests of the live model."},
        actor=THE_APP,
    )
    found = ask(screen)
    assert [it for it in found["changes"] if it["kind"] == "measure"] == []


def test_a_point_without_enough_scores_is_a_gap_with_its_reason(
    screen: TestClient, line: LiveLine
) -> None:
    line.monitoring.kept_points[CLAIMS_LINE_ID] = []
    line.score(V3, LAST - DAY, 5, 10, state=PointState.NOT_RUN, reason="9 of 19 got no score.")
    (day,) = ask(screen)["quality"]["days"]
    assert (day["rate"], day["reason"]) == (None, "9 of 19 got no score.")


def test_a_version_has_no_answers_from_before_its_first_request(
    screen: TestClient, line: LiveLine
) -> None:
    """The point of the third day covers seven days, but the version was live on three."""
    line.tell_the_story()
    third = on(ask(screen)["quality"]["days"], SWITCH.replace(hour=0) + 3 * DAY, version_id=V3)
    assert third["since"] == "2026-11-02T00:00:00Z", "the first requests came with the move"


def test_the_panel_says_where_a_rule_removed_old_numbers(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()
    begins = ask(screen)["quality"]["begins"]
    assert begins == {
        "at": "2026-10-03T00:00:00Z",
        "reason": "Older numbers were removed after 60 days, by the rule for them.",
        "was_removed": True,
    }
    assert ask(screen)["traffic"]["begins"] is None
    assert ask(screen, days=30)["quality"]["begins"] is None, "that is before these 30 days"


def test_the_time_limit_of_another_project_says_nothing_here(
    screen: TestClient, line: LiveLine
) -> None:
    line.requests(LAST - 10 * DAY, 3, V3)
    details = {"what": "traffic", "before": (LAST - 5 * DAY).isoformat(), "rule_days": 90}
    line.note(LAST, REMOVED, "limit", details, project_id="another-project")
    assert not ask(screen)["traffic"]["begins"]["was_removed"]
    line.note(LAST, REMOVED, "limit", details, project_id=CLAIMS_PROJECT_ID)
    assert ask(screen)["traffic"]["begins"]["was_removed"]


def test_the_panel_says_where_the_first_numbers_begin(screen: TestClient, line: LiveLine) -> None:
    line.requests(LAST - 10 * DAY, 3, V3)
    begins = ask(screen)["traffic"]["begins"]
    assert begins["at"] == "2026-12-15T00:00:00Z"
    assert not begins["was_removed"]


# --- Drift -----------------------------------------------------------------------------------------


def test_drift_is_the_largest_clear_change(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    days = ask(screen)["drift"]["days"]
    assert on(days, LAST - 60 * DAY)["change"] == 0
    assert on(days, LAST)["change"] == pytest.approx(0.24)
    assert "claims-appeal" in on(days, LAST)["reason"]


def test_too_few_requests_are_not_a_drift_of_zero(screen: TestClient, line: LiveLine) -> None:
    line.monitoring.kept_points[CLAIMS_LINE_ID] = []
    line.questions(LAST, size=4, state=PointState.NOT_ENOUGH_DATA, reason="Only 4 requests.")
    (day,) = ask(screen)["drift"]["days"]
    assert (day["change"], day["size"], day["reason"]) == (None, 4, "Only 4 requests.")


# --- Traffic and savings ---------------------------------------------------------------------------


def test_the_share_counts_what_a_model_got(screen: TestClient, line: LiveLine) -> None:
    day = LAST - 2 * DAY
    line.requests(day, 4, V3)
    line.requests(day, 5, None)
    line.requests(day, 7, V3, is_test=True)
    line.requests(day, 2, None, kind=None, result=Result.REFUSED)
    line.requests(day, 1, "another-version", line_id="another-line", kind=ModelKind.TUNED)
    found = on(ask(screen)["traffic"]["days"], day)
    assert found["requests"] == 10
    assert found["versions"] == [{"version_id": V3, "requests": 4}]


def test_the_savings_are_those_of_the_home_page(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    days = ask(screen)["savings"]["days"]
    # One request is 1,000 tokens in and 200 out: 0.01 at the old price, 0.008 at the new one.
    # 36 seconds of a GPU for 4.00 an hour are 0.04.
    assert on(days, LAST - 26 * DAY)["saving"]["amount_micros"] == str(14 * 10_000 - 40_000)
    assert on(days, LAST - 3 * DAY)["saving"]["amount_micros"] == str(18 * 8_000 - 40_000)
    week = screen.get(
        "/api/v1/projects/home/value",
        params={"period": "week", "day": "2026-12-16", "line_id": CLAIMS_LINE_ID},
    ).json()
    here = [it for it in days if "2026-12-14" <= it["start"] < "2026-12-21"]
    assert sum(int(it["saving"]["amount_micros"]) for it in here) == int(
        week["total"]["saving"]["amount_micros"]
    )


def test_a_quiet_day_has_no_saving_and_no_share(screen: TestClient, line: LiveLine) -> None:
    line.tell_the_story()
    found = ask(screen)
    assert on(found["traffic"]["days"], QUIET_DAY)["requests"] == 0
    assert on(found["savings"]["days"], QUIET_DAY)["saving"] is None


# --- When something is missing ---------------------------------------------------------------------


def test_a_line_that_was_never_live_says_what_is_missing(
    screen: TestClient, line: LiveLine
) -> None:
    line.monitoring.kept_points.clear()
    found = ask(screen)
    assert found["changes"] == [it for it in found["changes"] if it["kind"] == "price"], (
        "only the baseline has a price"
    )
    for panel in ("quality", "drift", "traffic", "savings"):
        assert found[panel]["days"] == []
        assert found[panel]["nothing"]["reason"]


def test_a_module_that_is_not_there_leaves_the_other_panels(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()

    class Broken:
        def __getattr__(self, name: str) -> object:
            raise NotAvailableError(
                "The live checks are not part of this version.", next_step="Update the app."
            )

    registry.current().provide(Monitoring, Broken())  # type: ignore[arg-type]
    found = ask(screen)
    assert found["quality"]["nothing"]["reason"] == "The live checks are not part of this version."
    assert found["traffic"]["days"] and found["savings"]["days"]


def test_without_a_baseline_the_savings_say_where_to_choose_it(
    screen: TestClient, line: LiveLine
) -> None:
    line.tell_the_story()
    screen.put("/api/v1/projects/home/settings", json={})
    nothing = ask(screen)["savings"]["nothing"]
    assert nothing["screen_path"] == "/"


def test_an_unknown_line_is_refused(screen: TestClient) -> None:
    answer = screen.get(ADDRESS.replace(CLAIMS_LINE_ID, V2))
    assert answer.status_code == 404


# --- Other changes ---------------------------------------------------------------------------------


def test_the_way_back_and_the_end_have_marks_too(screen: TestClient, line: LiveLine) -> None:
    switch = {"from_version_id": V3, "to_version_id": V2, "had_break": True, "reason": "Worse."}
    line.note(LAST - 9 * DAY, "serving.switched", details={"to_version_id": V3})
    line.note(LAST - 8 * DAY, "serving.rolled_back", details=switch)
    line.note(LAST - 7 * DAY, "serving.line_taken_down", details={"version_id": V2})
    line.note(LAST - 6 * DAY, "serving.switched", "another-line", {"to_version_id": V3})
    found = [it for it in ask(screen)["changes"] if it["kind"] == "version"]
    assert [it["title"] for it in found] == [
        "v3 went live",
        "Back from v3 to v2",
        "v2 was taken down",
    ]
    assert found[1]["detail"] == "Some requests got no answer during the change."


def test_a_version_that_is_gone_keeps_its_mark(screen: TestClient, line: LiveLine) -> None:
    line.note(LAST - 9 * DAY, "serving.switched", details={"to_version_id": "gone"})
    found = [it for it in ask(screen)["changes"] if it["kind"] == "version"]
    assert [it["title"] for it in found] == ["A deleted version went live"]


def test_a_sync_without_a_change_and_the_moves_of_others_have_no_mark(
    screen: TestClient, line: LiveLine
) -> None:
    line.note(
        LAST - 3 * DAY,
        "sources.sync_finished",
        SOURCE_ID,
        {"added_count": 0, "skipped_count": 4},
        project_id=CLAIMS_PROJECT_ID,
    )
    line.note(
        LAST - 3 * DAY,
        "router.move_started",
        "move",
        {"task": "other", "from_target_id": "a", "to_target_id": "b", "percent": 10},
    )
    found = ask(screen, days=20)
    assert found["changes"] == []


def test_a_price_counts_from_its_day_and_not_from_when_it_was_entered(
    screen: TestClient, line: LiveLine
) -> None:
    target = next(it for it in line.router.targets.values() if it.kind is ModelKind.OPEN)
    path = "direct:sample-provider"
    line.router.targets[target.id] = type(target)(
        id=target.id, name=target.name, kind=target.kind, model_id="sample-open", price_path=path
    )
    facts = {"item": "sample-open", "path": path, "starts_on": "2026-12-20"}
    entered = LAST - 80 * DAY
    line.note(entered, "pricing.price_added", "price", facts, object_type="price")
    line.note(entered, "pricing.price_added", "x", {**facts, "item": "not-used"})
    (found,) = ask(screen, days=20)["changes"]
    assert (found["title"], found["at"]) == ("A new price for sample-open", "2026-12-20T00:00:00Z")
    assert found["recorded_at"] == "2026-10-06T00:00:00Z"


def test_a_very_long_log_is_cut_and_says_so(
    screen: TestClient, line: LiveLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(changes, "MOST", 3)
    monkeypatch.setattr(changes, "_PAGE", 2)
    for number in range(5):
        at = LAST - 5 * DAY + timedelta(hours=number)
        line.note(
            at, "evaluation.policy_changed", details={"version": number, "changed": "min_cases"}
        )
    found = ask(screen, days=20)
    assert [it["title"] for it in found["changes"]] == [
        f"Release rules, version {number}" for number in (2, 3, 4)
    ]
    assert found["changes"][0]["detail"] == "Changed: min cases."
    assert found["left_out_changes"]


def test_today_is_not_over_so_no_panel_has_it(screen: TestClient, line: LiveLine) -> None:
    line.requests(LAST - DAY, 3, V3)
    found = screen.get(ADDRESS, params={"days": 7}).json()
    assert found["until"] > found["whole_days_until"]
    assert found["traffic"]["days"] == [] or (
        found["traffic"]["days"][-1]["end"] == found["whole_days_until"]
    )


# --- The file for the screen -----------------------------------------------------------------------


def test_the_sample_of_the_screen_is_what_the_engine_answers(
    screen: TestClient, line: LiveLine
) -> None:
    """The tests of the screen use this file. `NX_WRITE_SAMPLES=1` writes it again."""
    line.tell_the_story()
    found = ask(screen)
    assert found["is_sample_data"]
    assert (found["since"], found["until"]) == ("2026-09-26T00:00:00Z", "2026-12-25T00:00:00Z")
    assert found["quality"]["days"][0]["until"] > REMOVED_BEFORE.isoformat()
    assert FIRST.isoformat().startswith(found["since"][:10])
    if os.environ.get("NX_WRITE_SAMPLES"):
        about = "Made up. Not a result. The engine worked it out from an invented model line."
        text = json.dumps({"about": about, "timeline": found}, ensure_ascii=False, indent=1)
        SAMPLE_FILE.parent.mkdir(exist_ok=True)
        SAMPLE_FILE.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))["timeline"] == found
