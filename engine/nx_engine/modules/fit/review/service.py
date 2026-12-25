"""Check each answer after 90 days against what was measured since then, and keep the result (FIT-15)."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Protocol

from pydantic import Field
from sqlalchemy import select

from nx_engine.contracts.cost import Cost, NetSaving, RealSaving
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunState,
    SubjectKind,
)
from nx_engine.contracts.fit import FitError, Verdict
from nx_engine.contracts.pricing import round_half_even
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import Registry, VersionStatus
from nx_engine.contracts.security import THE_APP, Security
from nx_engine.core import db
from nx_engine.core.types import ContractModel, Id, Money, UtcDatetime

from ..estimate.inputs import FitEstimateInputs
from ..estimate.payback import FitCaseName
from ..estimate.result import FitEstimate
from ..estimate.service import EstimateService
from ..models import ReviewRow, VerdictRow
from ..options.compare import FitOptionKind
from ..options.service import ComparisonService
from ..overrides import Overrides
from ..rivals.service import test_set_of
from ..verdict.facts import FitFacts, FitOptionFact, FitOptionState
from ..verdict.gather import Finder
from ..verdict.rules import RULES_VERSION
from ..verdict.service import SavedVerdict, VerdictService
from ..watch.volume import LAST_DAYS, Volume
from .cases import CHECK_AFTER, Case, Given, cases_of
from .report import LEAST_CASES, FitReviewRules, report
from .rules import (
    FitReviewBound,
    FitReviewExpected,
    FitReviewGroup,
    FitReviewMeasured,
    FitReviewOutcome,
    FitReviewTest,
    group_of,
    is_due,
    judge,
)

log = logging.getLogger(__name__)

_MOST_RUNS = 500
_WHAT = {
    Verdict.IMPROVE_PROMPT: FitOptionKind.IMPROVED_PROMPT,
    Verdict.USE_RETRIEVAL: FitOptionKind.RETRIEVAL,
    Verdict.USE_SMALLER_MODEL: FitOptionKind.SMALL_MODEL,
}
_PROMPTS = (FitOptionKind.CURRENT_PROMPT, FitOptionKind.IMPROVED_PROMPT)


class FitReview(ContractModel):
    """An answer beside what happened after it. Once it is checked, it never changes."""

    id: Id | None = Field(description="Empty while the check date has not come.")
    line_id: Id
    line_name: str
    verdict_id: Id = Field(description="The first answer of this case.")
    verdict: Verdict
    headline: str
    rules_version: str
    decided_at: UtcDatetime
    again: list[UtcDatetime] = Field(description="When the same answer was given again.")
    replaced_by: Verdict | None = Field(description="A newer answer ended the case early.")
    check_at: UtcDatetime
    checked_at: UtcDatetime | None
    group: FitReviewGroup
    outcome: FitReviewOutcome | None = Field(description="Empty until it is checked.")
    reason: str


class FitReviewDetails(ContractModel):
    """The same with the numbers. Before the check date these are the ones of today."""

    review: FitReview
    expected: FitReviewExpected
    measured: FitReviewMeasured


class FitReviewReport(ContractModel):
    """How often the answers of a project were right."""

    check_after_days: int
    least_cases: int
    rules: list[FitReviewRules]
    reviews: list[FitReview] = Field(description="Checked ones first, the newest at the top.")


class VolumeOf(Protocol):
    """The use of a task, measured between two moments. None for less than four weeks."""

    def __call__(
        self,
        project_id: str,
        line_id: str,
        inputs: FitEstimateInputs,
        after: datetime,
        until: datetime,
    ) -> Volume | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class _Saving:
    amount: Money | None
    bound: FitReviewBound
    months: list[str]
    note: str
    answered: bool
    """The tuned model answered requests in one of these months."""


class ReviewService:
    def __init__(
        self,
        *,
        projects: Projects,
        security: Security,
        evaluation: Evaluation,
        estimates: EstimateService,
        comparisons: ComparisonService,
        finder: Finder,
        verdicts: VerdictService,
        overrides: Overrides,
        volume_of: VolumeOf,
        cost: Callable[[], Cost | None],
        versions: Callable[[], Registry | None],
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        """``cost`` and ``versions`` give None when that module is off or played by a stand-in."""
        self._projects = projects
        self._audit = security.audit
        self._identity = security.identity
        self._evaluation = evaluation
        self._estimates = estimates
        self._comparisons = comparisons
        self._finder = finder
        self._verdicts = verdicts
        self._overrides = overrides
        self._volume_of = volume_of
        self._cost = cost
        self._versions = versions
        self._now = now
        self._new_id = new_id

    # --- checking

    def look(self) -> None:
        """Check every answer whose date has come. The app calls this at the start and once an hour."""
        with db.read_session() as session:
            known = set(session.scalars(select(ReviewRow.verdict_id)))
        for line_id, cases in self._cases().items():
            for case in cases:
                if case.first.id in known or not is_due(case.until, self._now()):
                    continue
                try:
                    self._check(line_id, case)
                except Exception:
                    # the other answers must not wait for this one
                    log.exception("The answer %s could not be checked", case.first.id)

    def _check(self, line_id: str, case: Case) -> None:
        line = self._projects.get_line(line_id)
        saved = self._verdicts.get(case.first.id)
        found = self._compare(line, case, saved)
        judged = judge(saved.verdict.verdict, found.expected, found.measured)
        with db.session() as session:
            row = ReviewRow(
                id=self._new_id(),
                project_id=line.project_id,
                line_id=line_id,
                verdict_id=case.first.id,
                rules_version=case.first.rules_version,
                checked_at=self._now(),
                group=found.review.group.value,
                outcome=judged.outcome.value,
                reason=judged.reason,
                expected=found.expected.model_dump(mode="json"),
                measured=found.measured.model_dump(mode="json"),
            )
            session.add(row)
            self._audit.record(
                "fit.verdict_checked",
                "fit_review",
                row.id,
                {
                    "line_id": line_id,
                    "verdict_id": case.first.id,
                    "verdict": case.first.verdict.value,
                    "rules_version": case.first.rules_version,
                    "group": row.group,
                    "outcome": row.outcome,
                },
                project_id=line.project_id,
                actor=THE_APP,
                session=session,
            )

    # --- reading

    def of_verdict(self, verdict_id: str) -> FitReviewDetails:
        """The case that an answer belongs to. Before the check date it says how things stand."""
        saved = self._verdicts.get(verdict_id)
        line = self._projects.get_line(saved.verdict.line_id)
        case = next(
            one for one in self._cases(line_id=line.id)[line.id] if verdict_id in one.verdict_ids
        )
        with db.read_session() as session:
            row = session.scalars(
                select(ReviewRow).where(ReviewRow.verdict_id == case.first.id)
            ).first()
        if row is None:
            return self._compare(line, case, self._verdicts.get(case.first.id))
        return FitReviewDetails(
            review=_review(line, case, row, self._now()),
            expected=FitReviewExpected.model_validate(row.expected),
            measured=FitReviewMeasured.model_validate(row.measured),
        )

    def of_project(self, project_id: str) -> FitReviewReport:
        self._projects.get(project_id)
        lines = {
            line.id: line for line in self._projects.list_lines(project_id, include_archived=True)
        }
        with db.read_session() as session:
            rows = {
                row.verdict_id: row
                for row in session.scalars(
                    select(ReviewRow).where(ReviewRow.project_id == project_id)
                )
            }
        reviews = [
            _review(lines[line_id], case, rows.get(case.first.id), self._now())
            for line_id, cases in self._cases(project_id=project_id).items()
            if line_id in lines
            for case in cases
        ]
        reviews.sort(key=lambda one: (one.checked_at is not None, one.decided_at), reverse=True)
        return FitReviewReport(
            check_after_days=CHECK_AFTER.days,
            least_cases=LEAST_CASES,
            rules=report(
                ((one.rules_version, one.group, one.outcome) for one in reviews if one.outcome),
                (one.rules_version for one in reviews if one.outcome is None),
                RULES_VERSION,
            ),
            reviews=reviews,
        )

    def _cases(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> dict[str, list[Case]]:
        """By the ID of the line."""
        query = select(
            VerdictRow.id,
            VerdictRow.line_id,
            VerdictRow.verdict,
            VerdictRow.decided_at,
            VerdictRow.rules_version,
            VerdictRow.headline,
        ).order_by(VerdictRow.id)
        if project_id is not None:
            query = query.where(VerdictRow.project_id == project_id)
        if line_id is not None:
            query = query.where(VerdictRow.line_id == line_id)
        answers: dict[str, list[Given]] = defaultdict(list)
        with db.read_session() as session:
            for row in session.execute(query):
                answers[row.line_id].append(
                    Given(
                        id=row.id,
                        line_id=row.line_id,
                        verdict=Verdict(row.verdict),
                        decided_at=row.decided_at,
                        rules_version=row.rules_version,
                        headline=row.headline,
                    )
                )
        return {line: cases_of(found) for line, found in answers.items()}

    # --- then and now

    def _compare(self, line: ModelLine, case: Case, saved: SavedVerdict) -> FitReviewDetails:
        """An answer beside what was measured until its check date, or until now."""
        estimate = self._estimate(saved.facts)
        until = min(case.until, self._now())
        saving = self._saving(line.id, case.first.decided_at, until)
        stopped = self._stopped(line, until, answered=saving.answered)
        volume, volume_note = self._volume(line, case.first.decided_at, until, estimate)
        overruled = any(
            one.verdict_id in case.verdict_ids
            or (
                one.verdict_id is None
                and one.overrules is case.first.verdict
                and case.first.decided_at <= one.created_at <= until
            )
            for one in self._overrides.of_line(line.id)
        )
        review = _review(line, case, None, self._now())
        return FitReviewDetails(
            review=review.model_copy(
                update={"group": group_of(overruled=overruled, stopped=stopped is not None)}
            ),
            expected=_expected(saved, estimate),
            measured=FitReviewMeasured(
                until=until,
                tuned=self._tuned_test(line.id, case.first.decided_at, until),
                option=self._option_test(line.id, case, saved.facts, until),
                volume=volume,
                volume_note=volume_note,
                saving=saving.amount,
                bound=saving.bound,
                saving_months=saving.months,
                saving_note=saving.note,
                stopped=stopped,
            ),
        )

    def _estimate(self, facts: FitFacts) -> FitEstimate | None:
        if facts.estimate is None:
            return None
        try:
            return self._estimates.get(facts.estimate.id)
        except FitError:
            return None

    # --- quality

    def _tuned_test(self, line_id: str, since: datetime, until: datetime) -> FitReviewTest | None:
        """The newest test of the version that is live. Without one, the newest test of any version
        that was made after the answer."""
        test_set = test_set_of(self._evaluation, line_id, self._comparisons.latest(line_id))
        if test_set is None:
            return None
        versions = self._versions()
        live = versions.live(line_id) if versions else None
        runs = [
            run
            for run in self._evaluation.list_runs(line_id, limit=_MOST_RUNS)
            if run.subject.kind is SubjectKind.VERSION
            and run.state is RunState.SUCCEEDED
            and run.test_set_id == test_set.id
            and run.score is not None
            and _ended(run) <= until
        ]
        of_live = [run for run in runs if live is not None and run.subject.version_id == live.id]
        newest = next(iter(of_live or [run for run in runs if _ended(run) > since]), None)
        if newest is None or newest.score is None:
            return None
        try:
            passes = self._evaluation.assess(newest.id).passed
        except EvaluationError:
            passes = None
        return FitReviewTest(
            label=newest.subject.label,
            passed=newest.score.passed,
            cases=newest.score.cases,
            passes=passes,
            at=_ended(newest),
        )

    def _option_test(
        self, line_id: str, case: Case, facts: FitFacts, until: datetime
    ) -> FitReviewTest | None:
        """The newest test of what the answer recommended. The one that the answer rests on is no
        proof of it."""
        kind = _WHAT.get(case.first.verdict)
        if kind is None:
            return None
        advised = [
            one
            for one in (facts.test.options if facts.test else [])
            if one.kind is kind and one.state is FitOptionState.PASSES
        ]
        for comparison in self._comparisons.of_line(line_id):
            if comparison.created_at <= case.first.decided_at:
                break
            for result in comparison.results:
                run = result.run
                if run is None or _ended(run) > until:
                    continue
                found = self._finder.option(result)
                if _is_same(found, kind, advised) and found.state in _HAS_RESULT:
                    return FitReviewTest(
                        label=found.label,
                        passed=found.passed,
                        cases=found.cases,
                        passes=_HAS_RESULT[found.state],
                        at=_ended(run),
                    )
        return None

    # --- volume

    def _volume(
        self, line: ModelLine, since: datetime, until: datetime, estimate: FitEstimate | None
    ) -> tuple[int | None, str]:
        found = (
            self._volume_of(line.project_id, line.id, estimate.inputs, since, until)
            if estimate
            else None
        )
        if found is None:
            return None, (
                f"Nothing measured the volume for at least {LAST_DAYS} days after the answer. "
                "Imported token use or the gateway would show it."
            )
        return found.per_month, f"{found.note}."

    # --- saving

    def _saving(self, line_id: str, since: datetime, until: datetime) -> _Saving:
        """The net saving of the whole months in between, on average. Training is in it (FIN-3)."""

        def nothing(note: str, *, answered: bool = False) -> _Saving:
            return _Saving(
                amount=None, bound=FitReviewBound.EXACT, months=[], note=note, answered=answered
            )

        cost = self._cost()
        if cost is None:
            return nothing("The costs are switched off, so nobody knows what tuning saved.")
        months = list(_whole_months(since, until))
        if not months:
            return nothing("There was no whole month after the answer yet.")
        # a GPU that lines of several projects share is split by the work of all of them
        with self._identity.whole_server():
            found = [cost.savings(line_id, month) for month in months]
        used = [one for one in found if one.requests and one.net is not None]
        if not used:
            unknown = next((one for one in found if one.net is None), None)
            return nothing(
                unknown.reason
                if unknown
                else "No tuned model of this line answered requests in a whole month after the "
                "answer."
            )
        currencies = {one.net.currency for one in used if one.net is not None}
        if len(currencies) > 1:
            return nothing(
                "The savings are in several currencies, and the app converts none.", answered=True
            )
        whole = sum(one.net.total_picos for one in used if one.net is not None)
        one_micro = 1_000_000
        return _Saving(
            amount=Money(
                amount_micros=round_half_even(Fraction(whole, one_micro * len(used))),
                currency=currencies.pop(),
            ),
            bound=_bound(used),
            months=[one.month for one in used],
            note="The average of the whole months in which the tuned model answered requests.",
            answered=True,
        )

    def _stopped(self, line: ModelLine, until: datetime, *, answered: bool) -> str | None:
        if line.archived_at is not None and line.archived_at <= until:
            return f"The model line was archived on {_day(line.archived_at)}."
        versions = self._versions()
        if not answered or versions is None or versions.live(line.id) is not None:
            return None
        ended = versions.list_versions(
            line.id, statuses=(VersionStatus.ROLLBACK_TARGET, VersionStatus.RETIRED)
        ).items
        if not ended:
            return "No tuned model of this line is live any more."
        last = max(one.status_changed_at for one in ended)
        return f"No tuned model of this line is live any more since {_day(last)}."


_HAS_RESULT: dict[FitOptionState, bool | None] = {
    FitOptionState.PASSES: True,
    FitOptionState.FAILS: False,
    FitOptionState.TOO_FEW_CASES: None,
}


def _is_same(found: FitOptionFact, kind: FitOptionKind, advised: Sequence[FitOptionFact]) -> bool:
    """The same prompt also counts when it is the current one by now."""
    if kind is FitOptionKind.IMPROVED_PROMPT:
        names = {one.prompt for one in advised if one.prompt}
        return found.kind is kind or (found.kind in _PROMPTS and found.prompt in names)
    if kind is FitOptionKind.SMALL_MODEL:
        return found.kind is kind and found.model_id in {one.model_id for one in advised}
    return found.kind is kind


def _expected(saved: SavedVerdict, estimate: FitEstimate | None) -> FitReviewExpected:
    fact = saved.facts.estimate
    saving, note = None, "Nobody had estimated a saving."
    if estimate is not None:
        months = estimate.inputs.months
        case = next(
            (one for one in estimate.result.cases if one.name is FitCaseName.EXPECTED), None
        )
        if case is not None:
            saving = Money(
                amount_micros=round_half_even(Fraction(case.net.amount_micros, months)),
                currency=case.net.currency,
            )
            note = f"The expected case of the estimate, with training spread over {months} months."
    return FitReviewExpected(
        quality=_quality(saved),
        volume=fact.volume if fact else None,
        break_even=fact.break_even if fact else None,
        has_break_even=fact is not None and fact.break_even_text is not None,
        saving=saving,
        saving_note=note,
    )


def _quality(saved: SavedVerdict) -> str:
    answer, facts = saved.verdict.verdict, saved.facts
    if not answer.is_no:
        said = "The tuned model passes the test."
        if facts.tuned is not None:
            said += (
                f" {facts.tuned.label} already had {facts.tuned.passed:,} of "
                f"{facts.tuned.cases:,} cases right."
            )
        return said
    kind = _WHAT.get(answer)
    advised = next(
        (
            one
            for one in (facts.test.options if facts.test else [])
            if one.kind is kind and one.state is FitOptionState.PASSES
        ),
        None,
    )
    if advised is not None:
        return f"{advised.label} passes, with {advised.passed:,} of {advised.cases:,} cases right."
    return "The answer says nothing about quality."


def _review(line: ModelLine, case: Case, row: ReviewRow | None, now: datetime) -> FitReview:
    replaced = case.replaced_by
    if replaced is not None:
        waiting = "A newer answer has taken its place. The app checks it within the hour."
    elif is_due(case.until, now):
        waiting = "Its check date has come. The app checks it within the hour."
    else:
        waiting = "Its check date has not come."
    return FitReview(
        id=row.id if row else None,
        line_id=line.id,
        line_name=line.name,
        verdict_id=case.first.id,
        verdict=case.first.verdict,
        headline=case.first.headline,
        rules_version=case.first.rules_version,
        decided_at=case.first.decided_at,
        again=[one.decided_at for one in case.again],
        replaced_by=replaced.verdict if replaced else None,
        check_at=case.until,
        checked_at=row.checked_at if row else None,
        group=FitReviewGroup(row.group) if row else FitReviewGroup.KEPT,
        outcome=FitReviewOutcome(row.outcome) if row else None,
        reason=row.reason if row else waiting,
    )


def _bound(savings: Iterable[NetSaving]) -> FitReviewBound:
    sides = {caveat.real_saving for one in savings for caveat in one.caveats}
    lower, higher = RealSaving.LOWER in sides, RealSaving.HIGHER in sides
    if lower and higher:
        return FitReviewBound.UNSURE
    if lower:
        return FitReviewBound.AT_MOST
    return FitReviewBound.AT_LEAST if higher else FitReviewBound.EXACT


def _whole_months(since: datetime, until: datetime) -> Iterator[str]:
    """The calendar months in UTC that begin after ``since`` and have ended by ``until``."""
    start = _next_month(since.astimezone(UTC).date())
    while (end := _next_month(start)) <= until.astimezone(UTC).date():
        yield f"{start:%Y-%m}"
        start = end


def _next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _ended(run: EvaluationRun) -> datetime:
    return run.finished_at or run.created_at


def _day(at: datetime) -> str:
    day = at.astimezone(UTC).date()
    return f"{day.day} {day:%B %Y}"
