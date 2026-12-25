"""Was an answer right? From the saved answers to the report of a project (#68).

All models, tests, volumes and savings are made up. The rules are tested in `test_review_rules.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa

from nx_engine.contracts.cost import Cost, NetSaving, RealSaving, SavingCaveat, SavingState
from nx_engine.contracts.evaluation import EvaluationRun, Subject, SubjectKind
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.security import THE_APP, AuditFilter, Security
from nx_engine.core import db, registry
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FakeProjects
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry
from nx_engine.fakes.router import FakeRouter
from nx_engine.modules.fit.line import FitOfALine
from nx_engine.modules.fit.models import ReviewRow, VerdictRow
from nx_engine.modules.fit.tests.test_estimate import import_use
from nx_engine.modules.fit.tests.test_watch import Watched, use
from nx_engine.modules.fit.tests.world import URL, Options

START = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
#: The whole months in the 90 days after the start.
MONTHS = ("2027-01", "2027-02")


class Savings(FakeCost):
    """What a tuned model saved, by month. A month that is not in it had no requests."""

    def __init__(self, **by_month: NetSaving) -> None:
        super().__init__()
        self.by_month = by_month

    def savings(self, line_id: str, month: str) -> NetSaving:
        none = NetSaving(
            line_id=line_id,
            month=month,
            state=SavingState.REPORTED,
            reason="Sample: no requests.",
            net=Money(0, "USD"),
        )
        return replace(self.by_month.get(month, none), month=month)


def saved(units: str, *, currency: str = "USD", real: RealSaving | None = None) -> NetSaving:
    """The tuned model answered 1,000 requests, and saved this after all costs."""
    return NetSaving(
        line_id=CLAIMS_LINE_ID,
        month="",
        state=SavingState.REPORTED,
        reason="Sample",
        requests=1_000,
        net=Money(round(float(units) * 100) * 10_000, currency),
        caveats=(SavingCaveat(text="Sample", real_saving=real),) if real else (),
    )


class Reviewed(Watched):
    """A line that has an answer, and a clock that a test can move past the check date."""

    def __init__(self, options: Options) -> None:
        self.cost: Cost | None = None
        super().__init__(options)
        self.now = START
        line = self
        finished = type(options.evaluation)._finished

        def finished_now(run: EvaluationRun) -> EvaluationRun:
            done = finished(line.options.evaluation, run)
            return replace(done, created_at=line.now, finished_at=line.now)

        options.evaluation._finished = finished_now  # type: ignore[method-assign]

    def rebuild(self) -> None:
        super().rebuild()
        self.service.reviews._cost = lambda: self.cost
        self.service.reviews._versions = lambda: self.versions

    def after(self, days: int = 90) -> dict[str, Any]:
        """Let days pass, look as the app does every hour, and return the report."""
        self.now += timedelta(days=days)
        self.service._look()
        return self.report()

    def report(self) -> dict[str, Any]:
        answer = self.client.get(f"{URL}/reviews", params={"project_id": CLAIMS_PROJECT_ID})
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def details(self, verdict_id: str | None = None) -> dict[str, Any]:
        """Of the oldest answer, unless a test names another one."""
        verdict_id = verdict_id or self.get("/verdicts")[-1]["id"]
        answer = self.client.get(f"{URL}/verdicts/{verdict_id}/review")
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def one(self) -> tuple[str, str, str]:
        """The group, the outcome and the reason of the only case."""
        [found] = self.report()["reviews"]
        return found["group"], found["outcome"], found["reason"]

    def test_version(self, passed: int, version_id: str = LIVE_VERSION_ID) -> None:
        """Somebody tests a tuned model with 200 cases."""
        evaluation = self.options.evaluation
        evaluation.by_kind[SubjectKind.VERSION] = (passed, 0, 40_000)
        subject = Subject(kind=SubjectKind.VERSION, version_id=version_id, label="Sample version")
        evaluation.run(CLAIMS_TEST_SET_ID, subject)


@pytest.fixture
def new(options: Options) -> Reviewed:
    return Reviewed(options)


def says_yes(line: Reviewed) -> Reviewed:
    line.price("7.20")
    line.test()
    line.estimate()
    assert line.decide()["verdict"] == "fine_tune"
    return line


def says_no_payback(line: Reviewed, **changes: Any) -> Reviewed:
    """2 billion tokens a month at 1 USD against two H100."""
    line.price("1.00")
    line.test()
    line.estimate(**changes)
    assert line.decide()["verdict"] == "no_payback"
    return line


def says_better_prompt(line: Reviewed) -> Reviewed:
    line.price("7.20")
    scores = line.options.evaluation.by_prompt
    scores["Decide the claim."], scores["Decide it in one word."] = (
        (120, 0, 40_000),
        (190, 0, 40_000),
    )
    line.test()
    line.estimate()
    assert line.decide()["verdict"] == "improve_prompt"
    return line


def goes_live_and_saves(line: Reviewed, **by_month: NetSaving) -> None:
    line.go_live()
    line.cost = Savings(**by_month)


# --- one answer, then and now


def test_a_yes_was_right_when_the_tuned_model_passes_and_saves(new: Reviewed) -> None:
    line = says_yes(new)
    goes_live_and_saves(line, **{"2027-01": saved("300"), "2027-02": saved("500")})
    line.now += timedelta(days=20)
    line.test_version(188)
    assert line.after(69)["reviews"][0]["outcome"] is None  # one day too early
    [found] = line.after(1)["reviews"]
    assert (found["outcome"], found["group"]) == ("right", "kept")
    assert found["reason"] == (
        "The tuned model passed its test, with 188 of 200 cases right, and saved 400 USD a month "
        "after all costs."
    )
    assert found["check_at"] == found["checked_at"] == "2027-03-25T09:00:00Z"

    details = line.details()
    expected, measured = details["expected"], details["measured"]
    assert expected["quality"] == "The tuned model passes the test."
    assert expected["volume"] == "2000000000"
    assert expected["saving"]["currency"] == "USD"
    assert int(expected["saving"]["amount_micros"]) > 0
    assert measured["tuned"]["passed"] == 188
    assert measured["saving"] == {"amount_micros": "400000000", "currency": "USD"}
    assert measured["saving_months"] == list(MONTHS)
    assert measured["volume"] is None and "at least 28 days" in measured["volume_note"]


def test_the_result_is_kept_once_and_the_log_says_that_the_app_did_it(new: Reviewed) -> None:
    line = says_yes(new)
    goes_live_and_saves(line, **{"2027-01": saved("300"), "2027-02": saved("500")})
    line.test_version(188)
    first = line.after()
    before = line.details()
    line.cost = Savings(**{"2027-01": saved("-300")})
    assert line.after(30) == first and line.details() == before
    found = registry.get(Security).audit.search(AuditFilter(action="fit.verdict_checked")).entries
    assert len(found) == 1
    assert (found[0].actor, found[0].project_id) == (THE_APP, CLAIMS_PROJECT_ID)
    assert found[0].details["outcome"] == "right"


def test_before_the_check_date_the_numbers_are_those_of_today(new: Reviewed) -> None:
    line = says_yes(new)
    goes_live_and_saves(line, **{"2027-01": saved("300")})
    assert line.report()["reviews"][0]["reason"] == "Its check date has not come."
    line.now += timedelta(days=40)
    found = line.details()
    assert found["review"]["outcome"] is None and found["review"]["checked_at"] is None
    assert found["measured"]["saving_months"] == ["2027-01"]
    assert found["measured"]["until"] == "2027-02-03T09:00:00Z"
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(ReviewRow)) == 0


@pytest.mark.parametrize(
    ("by_month", "passed", "outcome", "says"),
    [
        ({"2027-01": saved("100"), "2027-02": saved("-300")}, 188, "wrong", "cost 100 USD a month"),
        ({"2027-01": saved("300")}, 120, "wrong", "did not pass its test"),
        ({}, 188, "cannot_be_judged", "No tuned model of this line answered requests"),
        (
            {"2027-01": saved("300"), "2027-02": saved("300", currency="EUR")},
            188,
            "cannot_be_judged",
            "several currencies",
        ),
        (
            {"2027-01": saved("300"), "2027-02": saved("300", real=RealSaving.LOWER)},
            188,
            "cannot_be_judged",
            "saved at most 300 USD",
        ),
        ({"2027-01": saved("300", real=RealSaving.HIGHER)}, 188, "right", "saved 300 USD"),
        ({"2027-01": saved("300"), "2027-02": saved("-200")}, 188, "right", "saved 50.00 USD"),
    ],
)
def test_the_savings_of_the_whole_months_decide(
    new: Reviewed, by_month: dict[str, NetSaving], passed: int, outcome: str, says: str
) -> None:
    line = says_yes(new)
    goes_live_and_saves(line, **by_month)
    line.test_version(passed)
    line.after()
    group, found, reason = line.one()
    assert (group, found) == ("kept", outcome)
    assert says in reason, reason


def test_a_saving_without_a_baseline_or_without_the_costs_is_not_judged(new: Reviewed) -> None:
    line = says_yes(new)
    line.go_live()
    line.test_version(188)
    line.now += timedelta(days=89)
    assert "switched off" in line.details()["measured"]["saving_note"]
    missing = NetSaving(
        line_id=CLAIMS_LINE_ID,
        month="",
        state=SavingState.NO_BASELINE,
        reason="Sample: nobody has frozen what this work cost before.",
        requests=1_000,
    )
    line.cost = Savings(**{"2027-01": missing})
    line.after(1)
    assert line.one()[1:] == ("cannot_be_judged", missing.reason)


# --- somebody followed a "no"


def test_a_no_that_was_followed_cannot_be_judged(new: Reviewed) -> None:
    line = says_better_prompt(new)
    line.after()
    assert line.one() == (
        "kept",
        "cannot_be_judged",
        "Nobody tested a better prompt after the answer.",
    )
    assert "190 of 200 cases right" in line.details()["expected"]["quality"]


@pytest.mark.parametrize(("passed", "outcome"), [(184, "right"), (100, "wrong")])
def test_a_no_that_was_followed_is_judged_by_a_later_test_of_the_alternative(
    new: Reviewed, passed: int, outcome: str
) -> None:
    line = says_better_prompt(new)
    line.now += timedelta(days=30)
    line.options.evaluation.by_prompt["Decide it in one word."] = (passed, 0, 40_000)
    # by now it is the current prompt, and somebody tries a newer one
    line.options.start(
        prompt_id=line.prompt_ids[1], improved_prompt_id=line.options.prompt("Decide, please.")
    )
    line.after(60)
    group, found, reason = line.one()
    assert (group, found) == ("kept", outcome)
    assert f"with {passed} of 200 cases right" in reason
    assert line.details()["measured"]["option"]["at"] == "2027-01-24T09:00:00Z"


def test_a_later_test_with_too_few_cases_is_not_enough(new: Reviewed) -> None:
    line = says_better_prompt(new)
    line.now += timedelta(days=30)
    line.options.evaluation.by_prompt["Decide it in one word."] = (165, 0, 40_000)
    line.test()
    line.after(60)
    _, outcome, reason = line.one()
    assert outcome == "cannot_be_judged"
    assert "That is not enough to say whether it passes." in reason


# --- the volume


@pytest.mark.parametrize(
    ("a_day", "outcome", "says"),
    [(30_000_000, "right", "is below the break-even"), (900_000_000, "wrong", "is not below")],
)
def test_no_payback_is_judged_by_the_volume_after_the_answer(
    new: Reviewed, tmp_path: Path, a_day: int, outcome: str, says: str
) -> None:
    line = says_no_payback(new, task="Letters")  # somebody typed the volume
    path = tmp_path / "use.csv"
    last = START.date() + timedelta(days=60)
    # 40 days before the answer had a hundred times as much. They do not count.
    path.write_text(
        "\n".join(use(100, last, lambda ago: a_day if ago < 60 else 100 * a_day)), "utf-8"
    )
    line.now += timedelta(days=61)  # nobody can import a day that has not come
    import_use(line.client, path)
    line.after(29)
    _, found, reason = line.one()
    assert found == outcome and says in reason, reason
    measured = line.details()["measured"]
    assert measured["volume"] == str(round(a_day * 365 / 12))
    assert measured["volume_note"] == ("From the token use of 60 days, 2026-12-26 to 2027-02-23.")


def test_a_volume_of_less_than_four_weeks_says_too_little(new: Reviewed, tmp_path: Path) -> None:
    line = says_no_payback(new, task="Letters")
    path = tmp_path / "use.csv"
    last = START.date() + timedelta(days=27)
    path.write_text("\n".join(use(100, last, lambda _: 30_000_000)), "utf-8")
    line.now += timedelta(days=61)  # nobody can import a day that has not come
    import_use(line.client, path)
    line.after(29)
    assert line.one()[1] == "cannot_be_judged"
    assert "at least 28 days" in line.one()[2]


def test_the_gateway_measures_the_volume_of_a_task_that_no_tuned_model_answers(
    new: Reviewed,
) -> None:
    router = FakeRouter()
    sample = next(one for one in router.entries if one.input_tokens and one.decision.task)
    line = says_no_payback(new, task=sample.decision.task)
    router.entries[:] = [
        replace(
            sample,
            id=f"made-up-{number}",
            at=START + timedelta(days=number, hours=1),
            project_id=CLAIMS_PROJECT_ID,
            line_id=None,
            input_tokens=20_000_000 if number >= 0 else 2_000_000_000,
            output_tokens=10_000_000,
            is_test=False,
        )
        for number in range(-20, 100)
    ]
    line.router = router
    line.after(95)  # the app was closed for five days
    assert line.one()[1] == "right"
    measured = line.details()["measured"]
    assert measured["volume"] == str(round(30_000_000 * 365 / 12))
    assert measured["volume_note"] == "From the log of the gateway, the 90 days up to 2027-03-25."


# --- the groups of the report


def test_an_overruled_answer_is_reported_apart(new: Reviewed) -> None:
    line = says_no_payback(new)
    line.overrule()
    goes_live_and_saves(line, **{"2027-01": saved("-80")})
    line.test_version(188)
    report = line.after()
    [rules] = report["rules"]
    assert rules["groups"] == [
        {"group": "overruled", "right": 1, "wrong": 0, "cannot_be_judged": 0, "percent": None}
    ]
    assert "cost 80.00 USD a month more" in line.one()[2]


def test_a_line_that_was_archived_is_counted_apart(new: Reviewed) -> None:
    line = says_yes(new)
    projects = cast(FakeProjects, registry.get(Projects))
    lines = projects.lines
    lines[CLAIMS_LINE_ID] = replace(lines[CLAIMS_LINE_ID], archived_at=START + timedelta(days=50))
    line.after()
    [rules] = line.report()["rules"]
    assert [one["group"] for one in rules["groups"]] == ["stopped_early"]
    assert line.details()["measured"]["stopped"] == (
        "The model line was archived on 13 February 2027."
    )


def test_a_tuned_model_that_was_taken_back_is_counted_apart(new: Reviewed) -> None:
    line = says_yes(new)
    goes_live_and_saves(line, **{"2027-01": saved("-80")})
    line.test_version(188)
    versions = line.versions
    assert versions is not None
    live = versions.versions[LIVE_VERSION_ID]
    versions.versions[LIVE_VERSION_ID] = replace(
        live, status=VersionStatus.RETIRED, status_changed_at=START + timedelta(days=50)
    )
    line.after()
    group, outcome, _ = line.one()
    assert (group, outcome) == ("stopped_early", "wrong")
    assert line.details()["measured"]["stopped"] == (
        "No tuned model of this line is live any more since 13 February 2027."
    )


def test_a_line_that_never_had_a_tuned_model_was_not_stopped(new: Reviewed) -> None:
    line = says_yes(new)
    line.versions = FakeRegistry(samples=False)
    line.after()
    assert line.one()[:2] == ("kept", "cannot_be_judged")


def test_the_report_keeps_the_versions_of_the_rules_apart(new: Reviewed) -> None:
    line = says_yes(new)
    line.after()
    with db.session() as session:
        for table in (VerdictRow, ReviewRow):
            session.execute(sa.update(table).values(rules_version="1"))
    line.decide()
    report = line.report()
    assert [
        (one["rules_version"], one["is_current"], one["waiting"]) for one in report["rules"]
    ] == [
        ("2", True, 1),
        ("1", False, 0),
    ]
    assert (report["check_after_days"], report["least_cases"]) == (90, 10)
    assert [one["outcome"] for one in report["reviews"]] == ["cannot_be_judged", None]


# --- which answers are one case


def test_the_same_answer_twice_is_one_case(new: Reviewed) -> None:
    line = says_yes(new)
    line.now += timedelta(days=10)
    second = line.decide()["id"]
    [found] = line.after(80)["reviews"]
    assert found["again"] == ["2027-01-04T09:00:00Z"]
    assert found["outcome"] == "cannot_be_judged"
    assert line.details(second)["review"] == found


def test_another_answer_ends_the_case_early(new: Reviewed) -> None:
    line = says_yes(new)
    line.price("1.00", days_from_now=10)
    line.now += timedelta(days=10)
    line.service.watch.look()
    newer, older = line.report()["reviews"]
    assert (newer["verdict"], older["verdict"]) == ("no_payback", "fine_tune")
    assert older["replaced_by"] == "no_payback"
    assert older["reason"].startswith("A newer answer has taken its place.")
    done, waiting = line.after(0)["reviews"]
    assert (done["verdict"], done["checked_at"]) == ("fine_tune", "2027-01-04T09:00:00Z")
    assert (waiting["verdict"], waiting["outcome"]) == ("no_payback", None)


# --- around it


def test_one_answer_that_cannot_be_checked_does_not_stop_the_others(
    new: Reviewed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    line = says_yes(new)
    line.now += timedelta(days=100)
    line.decide()
    reviews, first = line.service.reviews, line.get("/verdicts")[-1]["id"]
    check: Callable[..., None] = reviews._check

    def fails_for_the_first(line_id: str, case: Any) -> None:
        if case.first.id == first:
            raise RuntimeError("Sample")
        check(line_id, case)

    monkeypatch.setattr(reviews, "_check", fails_for_the_first)
    found = line.after(90)["reviews"]
    assert [one["outcome"] is None for one in found] == [False, True]
    assert "could not be checked" in caplog.text
    assert found[1]["reason"].startswith("Its check date has come.")
    monkeypatch.undo()
    assert all(one["outcome"] for one in line.after(0)["reviews"])


def test_the_checks_go_with_the_model_line(new: Reviewed) -> None:
    line = says_yes(new)
    line.after()
    fit = FitOfALine(line.service.comparisons)
    held = {one.kind: one.count for one in fit.holdings(CLAIMS_LINE_ID)}
    assert held["checks whether an answer was right"] == 1
    fit.delete_line(CLAIMS_LINE_ID)
    report = line.report()
    assert (report["rules"], report["reviews"]) == ([], [])


def test_unknown_answers_and_projects_are_not_found(new: Reviewed) -> None:
    unknown = CLAIMS_LINE_ID
    assert new.client.get(f"{URL}/verdicts/{unknown}/review").status_code == 404
    answer = new.client.get(f"{URL}/reviews", params={"project_id": unknown})
    assert answer.status_code == 404
