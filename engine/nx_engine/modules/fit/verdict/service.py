"""Decide, keep and read verdicts (FIT-1), and the limits of the rules."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.fit import (
    VERDICT_DECIDED,
    FitError,
    FitVerdict,
    NextStep,
    Outcome,
    RuleFinding,
    Verdict,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Actor, Audit
from nx_engine.core import db, events

from ..estimate.result import FitEstimate
from ..estimate.service import EstimateService
from ..models import ComparisonRow, LimitsRow, VerdictRow
from ..overrides import Overrides
from .facts import FitFacts, FitLimits, FitTaskAnswers
from .gather import Finder, FitHint
from .rules import RULES_VERSION, Decision, FitScore, decide


@dataclass(frozen=True, slots=True, kw_only=True)
class Questions:
    """What the form starts with."""

    answers: FitTaskAnswers
    hints: list[FitHint]
    limits: FitLimits


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedVerdict:
    """A verdict with everything that it rests on."""

    verdict: FitVerdict
    project_id: str
    facts: FitFacts
    limits: FitLimits
    scores: tuple[FitScore, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkedOut:
    """An answer that is not saved yet."""

    facts: FitFacts
    limits: FitLimits
    decision: Decision


class VerdictService:
    def __init__(
        self,
        *,
        projects: Projects,
        audit: Audit,
        finder: Finder,
        estimates: EstimateService,
        overrides: Overrides,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        self._projects = projects
        self._audit = audit
        self._finder = finder
        self._estimates = estimates
        self._overrides = overrides
        self._now = now
        self._new_id = new_id

    # --- limits

    def limits(self, project_id: str) -> FitLimits:
        with db.read_session() as session:
            row = session.get(LimitsRow, project_id)
        if row is None:
            return FitLimits()
        return FitLimits(usable_examples=row.usable_examples, test_cases=row.test_cases)

    def set_limits(self, project_id: str, limits: FitLimits, reason: str) -> FitLimits:
        self._projects.get(project_id)
        if not reason.strip():
            raise FitError(
                "limits_reason_needed",
                "A change of the limits needs a reason, because it changes later answers.",
                "Write why the limits have to be different.",
            )
        old = self.limits(project_id)
        if old == limits:
            return old
        with db.session() as session:
            row = session.get(LimitsRow, project_id) or LimitsRow(project_id=project_id)
            row.usable_examples = limits.usable_examples
            row.test_cases = limits.test_cases
            row.reason = reason.strip()
            row.changed_at = self._now()
            session.add(row)
            self._audit.record(
                "fit.limits_changed",
                "fit_limits",
                project_id,
                {
                    "usable_examples": limits.usable_examples,
                    "usable_examples_before": old.usable_examples,
                    "test_cases": limits.test_cases,
                    "test_cases_before": old.test_cases,
                    "reason": reason.strip()[:300],
                },
                project_id=project_id,
                session=session,
            )
        return limits

    # --- deciding

    def questions(self, line_id: str) -> Questions:
        """The answers of the last time, and what the data says."""
        line = self._projects.get_line(line_id)
        last = self._last_row(line_id)
        return Questions(
            answers=FitFacts.model_validate(last.facts).answers if last else FitTaskAnswers(),
            hints=self._finder.hints(self._finder.examples(line_id)),
            limits=self.limits(line.project_id),
        )

    def decide(self, line_id: str, answers: FitTaskAnswers) -> SavedVerdict:
        """Look at everything as it is now, apply the rules, and save the answer."""
        self._projects.require_writable(line_id)
        return self._read(self.keep(line_id, self.work_out(line_id, answers)))

    def work_out(
        self, line_id: str, answers: FitTaskAnswers, estimate: FitEstimate | None = None
    ) -> WorkedOut:
        """Save nothing. An ``estimate`` that is not saved yet takes the place of the newest one."""
        limits = self.limits(self._projects.get_line(line_id).project_id)
        facts = self._finder.facts(line_id, answers, estimate)
        return WorkedOut(facts=facts, limits=limits, decision=decide(facts, limits))

    def keep(self, line_id: str, found: WorkedOut, actor: Actor | None = None) -> VerdictRow:
        """Save an answer, and close the overrides that it ends. ``actor`` is the app itself when
        nobody asked for this answer."""
        line = self._projects.get_line(line_id)
        decision = found.decision
        with db.session() as session:
            row = VerdictRow(
                id=self._new_id(),
                project_id=line.project_id,
                line_id=line_id,
                decided_at=self._now(),
                rules_version=RULES_VERSION,
                facts=found.facts.model_dump(mode="json"),
                limits=found.limits.model_dump(mode="json"),
                **_write(decision),
            )
            session.add(row)
            self._audit.record(
                "fit.verdict_decided",
                "fit_verdict",
                row.id,
                {
                    "line_id": line_id,
                    "verdict": decision.verdict.value,
                    "rule": decision.decided_by.rule,
                    "rules_version": RULES_VERSION,
                },
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
            self._close_overrides(session, line_id, decision, actor)
            session.flush()
            events.publish(VERDICT_DECIDED, {"line_id": line_id, "verdict_id": row.id})
        return row

    def _close_overrides(
        self, session: Session, line_id: str, decision: Decision, actor: Actor | None
    ) -> None:
        """An override counts against one answer. When the answer changes, it is over."""
        active = self._overrides.active(line_id)
        if active is not None and active.overrules is not decision.verdict:
            self._overrides.close_answered(session, line_id, decision.headline, actor)

    # --- reading

    def latest(self, line_id: str) -> SavedVerdict | None:
        row = self._last_row(line_id)
        return self._read(row) if row else None

    def of_line(self, line_id: str) -> Sequence[SavedVerdict]:
        """The newest first."""
        with db.read_session() as session:
            rows = session.scalars(self._query(line_id)).all()
        return [self._read(row) for row in rows]

    def get(self, verdict_id: str) -> SavedVerdict:
        with db.read_session() as session:
            row = session.get(VerdictRow, verdict_id)
        if row is None:
            raise FitError(
                "verdict_not_found",
                "This answer of the fit check does not exist.",
                "Open the fit check of the model line and choose one from the list.",
                status=404,
            )
        return self._read(row)

    @staticmethod
    def _query(line_id: str) -> Any:
        return (
            select(VerdictRow).where(VerdictRow.line_id == line_id).order_by(VerdictRow.id.desc())
        )

    def _last_row(self, line_id: str) -> VerdictRow | None:
        with db.read_session() as session:
            row: VerdictRow | None = session.scalars(self._query(line_id).limit(1)).first()
        return row

    def _read(self, row: VerdictRow) -> SavedVerdict:
        facts = FitFacts.model_validate(row.facts)
        limits = FitLimits.model_validate(row.limits)
        findings = tuple(_read_finding(saved) for saved in row.findings)
        return SavedVerdict(
            verdict=FitVerdict(
                id=row.id,
                line_id=row.line_id,
                verdict=Verdict(row.verdict),
                decided_at=row.decided_at,
                rules_version=row.rules_version,
                headline=row.headline,
                decided_by=next(one for one in findings if one.rule == row.decided_by),
                findings=findings,
                next_step=NextStep(**row.next_step),
                missing=tuple(row.missing),
                warnings=tuple(row.warnings),
                changed_since=tuple(self._changed_since(row, facts, limits)),
            ),
            project_id=row.project_id,
            facts=facts,
            limits=limits,
            scores=tuple(FitScore.model_validate(saved) for saved in row.scores),
        )

    def _changed_since(self, row: VerdictRow, facts: FitFacts, limits: FitLimits) -> list[str]:
        """What is different now. It compares what the answer rests on, not the answer itself."""
        found: list[str] = []
        if row.rules_version != RULES_VERSION:
            found.append("The rules of the app have changed.")
        if limits != self.limits(row.project_id):
            found.append("The limits of the rules have changed.")
        estimate = self._estimates.latest(row.line_id)
        if estimate is not None:
            if facts.estimate is None or facts.estimate.id != estimate.id:
                found.append("There is a newer estimate of cost and payback.")
            elif estimate.changed_since != facts.estimate.changed_since:
                found += estimate.changed_since
        with db.read_session() as session:
            newest = session.scalar(
                select(ComparisonRow.id)
                .where(ComparisonRow.line_id == row.line_id)
                .order_by(ComparisonRow.id.desc())
                .limit(1)
            )
        if newest is not None and (facts.test is None or facts.test.id != newest):
            found.append("The cheaper options were tested again.")
        elif facts.test is not None and facts.test.running:
            found.append("The test of the cheaper options was still running.")
        examples = self._finder.examples(row.line_id)
        if examples != facts.examples and examples is not None:
            found.append(f"The examples have changed. Now {examples.usable:,} are usable.")
        if self._finder.new_facts(row.line_id) != facts.new_facts:
            found.append("The app has checked again what the base model knows about the examples.")
        return found


def _write(decision: Decision) -> dict[str, Any]:
    return {
        "verdict": decision.verdict.value,
        "headline": decision.headline,
        "findings": [
            {
                "rule": one.rule,
                "title": one.title,
                "outcome": one.outcome.value,
                "detail": one.detail,
                "value": one.value,
                "limit": one.limit,
                "points_to": one.points_to.value if one.points_to else None,
            }
            for one in decision.findings
        ],
        "decided_by": decision.decided_by.rule,
        "next_step": {"text": decision.next_step.text, "action": decision.next_step.action},
        "missing": list(decision.missing),
        "warnings": list(decision.warnings),
        "scores": [one.model_dump(mode="json") for one in decision.scores],
    }


def _read_finding(saved: dict[str, Any]) -> RuleFinding:
    points_to = saved["points_to"]
    return RuleFinding(
        **{
            **saved,
            "outcome": Outcome(saved["outcome"]),
            "points_to": Verdict(points_to) if points_to else None,
        }
    )
