"""The written rule for billable model lines (FIN-5). Every line and version here is made up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nx_engine.contracts.cost import CostError
from nx_engine.modules.cost.finance.charges import PaidRun
from nx_engine.modules.cost.finance.counting import (
    KnownLine,
    LiveTime,
    count_lines,
    count_runs,
    in_words,
)
from nx_engine.modules.cost.finance.month import Month
from nx_engine.modules.cost.finance.reports import (
    CostCountingRule,
    CostLineCount,
    LineCountsWhen,
    RunKind,
)
from nx_engine.modules.cost.names import CostOwner

NOVEMBER = Month(2026, 11)
AFTER = datetime(2026, 12, 5, tzinfo=UTC)
LINE = CostOwner(id="l1", label="Sample line")
PROJECT = CostOwner(id="p1", label="Sample project")

DEFAULT = CostCountingRule()
FIVE_DAYS = CostCountingRule(at_least_days=5)
LAST_DAY = CostCountingRule(line_counts_when=LineCountsWhen.LIVE_ON_LAST_DAY)


def at(day: int, hour: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def live(start: datetime, end: datetime | None, version: str = "v1", run: str = "r1") -> LiveTime:
    return LiveTime(LINE, PROJECT, version, run, start, end)


def known(line: CostOwner) -> KnownLine:
    return KnownLine(line, PROJECT, at(1, month=6))


def count(rule: CostCountingRule, *times: LiveTime, now: datetime = AFTER) -> CostLineCount:
    (line,) = count_lines(rule, NOVEMBER, now, [known(LINE)], times)
    return line


def test_the_months() -> None:
    assert Month.of(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == Month(2026, 12)
    east = datetime(2027, 1, 1, 1, 0, tzinfo=UTC).astimezone(tz=None)
    assert Month.of(east) == Month(2027, 1)
    assert (str(Month(2026, 12).next()), str(Month(2027, 1).before())) == ("2027-01", "2026-12")
    assert Month(2026, 12).end == datetime(2027, 1, 1, tzinfo=UTC)
    assert Month(2028, 2).last_day.day == 29
    assert Month.read("2026-11") == NOVEMBER
    assert NOVEMBER.words == "November 2026"


@pytest.mark.parametrize("text", ["2026-13", "2026-1", "0000-01", "november", "2026-11-01", ""])
def test_what_is_not_a_month(text: str) -> None:
    with pytest.raises(CostError, match="is not a month"):
        Month.read(text)


def test_a_line_that_was_live_for_one_day() -> None:
    """The written rule decides, and it is shown."""
    one_day = live(at(10, 9), at(10, 17))
    line = count(DEFAULT, one_day)
    assert (line.counts, line.days_live) == (True, 1)
    assert line.reason == (
        "It was live on 1 day of November 2026, with v1. The rule asks for at least 1 day."
    )
    line = count(FIVE_DAYS, one_day)
    assert not line.counts
    assert line.reason.endswith("The rule asks for at least 5 days.")
    line = count(LAST_DAY, one_day)
    assert not line.counts
    assert line.reason.endswith("it was not live on the last day, 30 November 2026.")


@pytest.mark.parametrize(
    ("start", "end", "days"),
    [
        (at(10, 23), at(11, 1), 2),  # around midnight
        (at(10), at(11), 1),  # ends at 00:00, so the 11th is not touched
        (at(10), at(10), 1),  # for no time at all: it was live
        (at(1, month=10), at(1), 0),  # ended when the month began
        (at(1, month=10), at(1, 1), 1),
        (at(1, month=10), None, 30),  # live before, and still
        (at(30, 23), None, 1),
        (at(1, month=12), None, 0),
        (at(1), at(20), 19),
    ],
)
def test_the_days_on_which_a_version_was_live(
    start: datetime, end: datetime | None, days: int
) -> None:
    assert len(live(start, end).days(NOVEMBER, NOVEMBER.end)) == days
    assert count(DEFAULT, live(start, end)).days_live == days


def test_days_in_which_two_versions_were_live_count_once() -> None:
    line = count(DEFAULT, live(at(1), at(10, 12), "v1"), live(at(10, 12), at(12), "v2", "r2"))
    assert line.days_live == 11
    assert line.versions == ["v1", "v2"]
    assert "with v1 and v2" in line.reason


def test_every_line_has_an_answer() -> None:
    other = CostOwner(id="l2", label="Sample line without a model")
    found = count_lines(DEFAULT, NOVEMBER, AFTER, [known(other), known(LINE)], [live(at(3), at(5))])
    assert [(it.line.id, it.counts) for it in found] == [("l1", True), ("l2", False)]
    assert found[1].reason == "It was not live in November 2026."


def test_a_line_that_was_deleted_still_counts_for_the_month_in_which_it_was_live() -> None:
    (line,) = count_lines(DEFAULT, NOVEMBER, AFTER, [], [live(at(3), at(5))])
    assert line.counts
    assert line.deleted
    assert line.line.label == "Sample line"
    assert line.reason.endswith("The line was deleted since.")
    # and it is not named in a month in which it was not live
    assert not count_lines(DEFAULT, Month(2026, 12), AFTER, [], [live(at(3), at(5))])


def test_a_line_that_is_newer_than_the_month_is_not_in_it() -> None:
    new = KnownLine(LINE, PROJECT, at(2, month=12))
    assert not count_lines(DEFAULT, NOVEMBER, AFTER, [new], [])
    # unless it was live then: a clock that was wrong hides nothing
    (line,) = count_lines(DEFAULT, NOVEMBER, AFTER, [new], [live(at(3), at(5))])
    assert (line.counts, line.deleted) == (True, False)


def test_a_month_that_is_not_over_says_so() -> None:
    today = at(20, 12)
    assert count(DEFAULT, now=today).reason == "It has not been live in November 2026 so far."
    line = count(LAST_DAY, live(at(19), None), now=today)
    assert (line.counts, line.days_live) == (True, 2)
    assert line.reason == (
        "It was live on 2 days of November 2026 so far, with v1. "
        "The rule asks for the last day, and it was live today."
    )
    assert not count(LAST_DAY, live(at(19), at(19, 5)), now=today).counts


def test_the_same_input_gives_the_same_answer() -> None:
    times = [live(at(1), at(3), "v1"), live(at(3), None, "v2", "r2")]
    assert count(DEFAULT, *times) == count(DEFAULT, *times)


def test_the_rule_in_words() -> None:
    assert in_words(DEFAULT).startswith(
        "A model line counts when one of its versions was live on at least 1 day of the month."
    )
    assert "Retrains and experiments are included" in in_words(DEFAULT)
    assert "live on the last day" in in_words(LAST_DAY)
    every = CostCountingRule(count_retrains=True, count_experiments=True)
    assert in_words(every).endswith("Each retrain and each experiment counts too.")


def test_the_first_model_a_retrain_and_an_experiment() -> None:
    times = [live(at(3), at(10), "v1", "r1"), live(at(10), None, "v3", "r3")]
    runs = [PaidRun(run, "p1", "l1", at(1) + timedelta(days=n)) for n, run in enumerate("abc")]
    runs = [PaidRun(f"r{n}", "p1", "l1", run.first_cost_at) for n, run in enumerate(runs, 1)]
    lines: dict[str | None, CostOwner | None] = {"l1": LINE}
    projects: dict[str | None, CostOwner | None] = {"p1": PROJECT}

    def kinds(rule: CostCountingRule) -> list[tuple[RunKind, bool]]:
        found = count_runs(rule, NOVEMBER, AFTER, runs, times, lines, projects)
        assert all(run.reason for run in found)
        return [(run.kind, run.counts) for run in found]

    first, experiment, retrain = RunKind.FIRST_MODEL, RunKind.EXPERIMENT, RunKind.RETRAIN
    assert kinds(DEFAULT) == [(first, False), (experiment, False), (retrain, False)]
    every = CostCountingRule(count_retrains=True, count_experiments=True)
    # the first model is the line itself, so it never counts twice
    assert kinds(every) == [(first, False), (experiment, True), (retrain, True)]

    found = count_runs(DEFAULT, NOVEMBER, AFTER, runs, times, lines, projects)
    assert found[2].reason == "A retrain: v3 went live after v1. Retrains are included."
    assert found[1].reason == (
        "An experiment: its model did not go live by the end of November 2026. "
        "Experiments are included."
    )


def test_a_model_that_goes_live_later_was_an_experiment_in_its_month() -> None:
    later = [live(at(4, month=12), None, "v1", "r1")]
    run = PaidRun("r1", "p1", "l1", at(28))
    (found,) = count_runs(DEFAULT, NOVEMBER, AFTER, [run], later, {}, {})
    assert found.kind is RunKind.EXPERIMENT
    assert found.line is None


def test_a_version_that_comes_back_does_not_turn_its_run_into_a_retrain() -> None:
    times = [
        live(at(3), at(10), "v1", "r1"),
        live(at(10), at(12), "v2", "r2"),
        live(at(12), None, "v1", "r1"),
    ]
    run = PaidRun("r1", "p1", "l1", at(1))
    (found,) = count_runs(DEFAULT, NOVEMBER, AFTER, [run], times, {}, {})
    assert found.kind is RunKind.FIRST_MODEL
