"""Work out the answer of a line again when a price, the volume or a model has changed (FIT-14).

The app looks at every line that has an answer at the start, once an hour, and at once when a price
changes. It compares today with what the answer rests on. A change by more than the limit gives a new
estimate and a new answer. Nothing else happens by itself: no version, route or server is touched.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import Field
from sqlalchemy import select

from nx_engine.contracts.catalogue import CatalogueError
from nx_engine.contracts.compute import ComputeError
from nx_engine.contracts.datasets import DatasetsError
from nx_engine.contracts.fit import LINE_CHECKED, FitError, Override, Verdict
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import THE_APP, Security
from nx_engine.core import db, events
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from ..estimate import words
from ..estimate.inputs import FitEstimateInputs, FitTrainingInput
from ..estimate.payback import FitCaseName
from ..estimate.proposal import PriceOf
from ..estimate.result import FitEstimate, FitEstimateResult
from ..estimate.service import EstimateService
from ..models import CheckRow, VerdictRow, WatchRow
from ..overrides import Overrides
from ..rivals.service import RivalService
from ..usage.service import UsageService
from ..verdict.gather import Finder
from ..verdict.page import NAMES
from ..verdict.service import SavedVerdict, VerdictService
from . import changes
from .advice import FitAdvice, FitKeepOutcome, Given, Live, advise
from .changes import FitWatched, FitWatchedValue
from .volume import Volume, from_gateway, from_imports, with_volume

log = logging.getLogger(__name__)

USUAL_LIMIT = 10  # percent, proposed
_MOST_CHECKS = 200

#: What a neighbour says when an estimate cannot be worked out, for example without its dataset.
_REFUSALS = (FitError, DatasetsError, CatalogueError, ComputeError)


class FitCheck(ContractModel):
    """One time that the app worked out the answer again. It stays in the history."""

    id: Id
    line_id: Id
    checked_at: UtcDatetime
    by_hand: bool
    changes: list[FitWatchedValue]
    because: str | None = Field(description="What another part of the app had found, if it asked.")
    volume_note: str
    problem: str | None
    answer_before: Verdict
    answer: Verdict
    verdict_before_id: str
    verdict_id: str | None = Field(description="Empty when there is no new answer.")
    estimate_id: str | None
    advice: FitAdvice | None = Field(description="Empty when no tuned model is live.")
    seen_at: UtcDatetime | None
    seen_by: str | None
    note: str


class FitAlert(ContractModel):
    """Something that nobody has seen yet. A line has at most one."""

    check_id: Id
    line_id: Id
    line_name: str
    since: UtcDatetime
    headline: str
    detail: str
    answer_before: Verdict
    answer: Verdict
    advice: FitKeepOutcome | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Compared:
    """What an answer rests on, then and now."""

    answer: SavedVerdict
    values: list[FitWatchedValue]
    inputs: FitEstimateInputs | None
    """For a new estimate, with the volume of today."""
    estimated_at: datetime | None
    """When somebody has saved the newest estimate."""
    volume_note: str

    @property
    def changes(self) -> list[FitWatchedValue]:
        return [one for one in self.values if one.counts]


class WatchService:
    def __init__(
        self,
        *,
        projects: Projects,
        security: Security,
        usage: UsageService,
        estimates: EstimateService,
        rivals: RivalService,
        finder: Finder,
        verdicts: VerdictService,
        overrides: Overrides,
        versions: Callable[[], Registry | None],
        gateway: Callable[[], Router | None],
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        """``versions`` and ``gateway`` give None when that module is off or played by a stand-in."""
        self._projects = projects
        self._audit = security.audit
        self._identity = security.identity
        self._usage = usage
        self._estimates = estimates
        self._rivals = rivals
        self._finder = finder
        self._verdicts = verdicts
        self._overrides = overrides
        self._versions = versions
        self._gateway = gateway
        self._now = now
        self._new_id = new_id
        self._one_at_a_time = threading.Lock()
        self.looked_at: datetime | None = None
        """When the app last compared all lines. None before the first time."""

    # --- the limit

    def limit(self, project_id: str) -> int:
        with db.read_session() as session:
            row = session.get(WatchRow, project_id)
        return row.change_percent if row else USUAL_LIMIT

    def set_limit(self, project_id: str, percent: int) -> int:
        self._projects.get(project_id)
        before = self.limit(project_id)
        if before == percent:
            return percent
        with db.session() as session:
            row = session.get(WatchRow, project_id) or WatchRow(project_id=project_id)
            row.change_percent, row.changed_at = percent, self._now()
            session.add(row)
            self._audit.record(
                "fit.watch_changed",
                "fit_watch",
                project_id,
                {"change_percent": percent, "change_percent_before": before},
                project_id=project_id,
                session=session,
            )
        return percent

    # --- looking

    def look(self) -> None:
        """Compare every line that has an answer, and check those where enough has changed."""
        with db.read_session() as session:
            lines = session.scalars(select(VerdictRow.line_id).distinct()).all()
        for line_id in sorted(lines):
            try:
                self._look_at(line_id)
            except Exception:
                # the other lines must not wait for this one
                log.exception("The model line %s could not be compared", line_id)
        self.looked_at = self._now()

    def _look_at(self, line_id: str) -> None:
        try:
            self._projects.require_writable(line_id)
        except ProjectsError:  # archived or deleted
            return
        with self._one_at_a_time:
            found = self.compare(line_id)
            if found is not None and found.changes and not self._knows(line_id, found):
                self._check(line_id, found, by_hand=False)

    def _knows(self, line_id: str, found: Compared) -> bool:
        """The last check had the same changes and could not give an answer. It would fail again, until
        somebody saves another estimate."""
        last = next(iter(self.of_line(line_id, limit=1)), None)
        if last is None or last.problem is None or last.changes != found.changes:
            return False
        return found.estimated_at is None or found.estimated_at <= last.checked_at

    def compare(self, line_id: str) -> Compared | None:
        """None when the line has no answer yet."""
        line = self._projects.get_line(line_id)
        answer = self._verdicts.latest(line_id)
        if answer is None:
            return None
        newest = self._estimates.latest(line_id)
        rests_on = self._estimate_of(answer)
        if newest is None or rests_on is None:
            return Compared(
                answer=answer, values=[], inputs=None, estimated_at=None, volume_note=""
            )
        now, limit = self._now(), self.limit(line.project_id)
        volume = self._volume(line.project_id, line_id, newest.inputs, now)
        inputs = with_volume(newest.inputs, volume) if volume else newest.inputs
        old, facts = rests_on.inputs, answer.facts
        calculator = self._estimates.calculator
        found = [
            changes.price(
                FitWatched.REPLACED_PRICE,
                rests_on.result.replaced_price,
                calculator.replaced(old, now),
                limit,
            ),
            changes.price(
                FitWatched.GPU_PRICE,
                rests_on.result.gpu_price,
                calculator.serving(old, now).price,
                limit,
            ),
            changes.rival(facts.rival, self._finder.rival(line_id, old), limit),
            changes.volume(old.volume, volume, limit),
            *changes.models(
                facts.models,
                self._finder.models(old),
                answer.verdict.decided_at.date(),
                now.date(),
            ),
        ]
        return Compared(
            answer=answer,
            values=[one for one in found if one is not None],
            inputs=inputs,
            estimated_at=newest.created_at,
            volume_note=volume.told(limit)
            if volume
            else "The volume was entered by hand, and nothing measures it. The app does not follow it."
            if inputs.volume is not None
            else "The volume is not known.",
        )

    def _estimate_of(self, answer: SavedVerdict) -> FitEstimate | None:
        used = answer.facts.estimate
        return self._estimates.get(used.id) if used else None

    def _volume(
        self, project_id: str, line_id: str, inputs: FitEstimateInputs, now: datetime
    ) -> Volume | None:
        """The gateway knows best, once the tuned model answers. Before that, the imported token use
        counts, unless somebody has entered another volume by hand."""
        gateway = self._gateway()
        found = from_gateway(gateway, project_id, line_id, now) if gateway else None
        if found is None and inputs.volume_note:
            with db.read_session() as session:
                found = from_imports(session, project_id, inputs, self._price_of(project_id))
        return found

    def volume_between(
        self,
        project_id: str,
        line_id: str,
        inputs: FitEstimateInputs,
        after: datetime,
        until: datetime,
    ) -> Volume | None:
        """What was measured in this time, whether somebody had entered another volume or not."""
        gateway = self._gateway()
        found = (
            from_gateway(gateway, project_id, line_id, until, after=after, task=inputs.task)
            if gateway
            else None
        )
        if found is None:
            price_of = self._price_of(project_id)
            with db.read_session() as session:
                found = from_imports(
                    session, project_id, inputs, price_of, after=after, until=until
                )
        return found

    def _price_of(self, project_id: str) -> PriceOf:
        return lambda model, day: self._usage.price_of(project_id, model, day)

    # --- checking

    def check_now(self, line_id: str) -> FitCheck:
        """Somebody asks for it. It also counts when nothing has changed."""
        self._projects.require_writable(line_id)
        with self._one_at_a_time:
            found = self.compare(line_id)
            if found is None:
                raise FitError(
                    "nothing_to_check",
                    "This model line has no answer that could be checked again.",
                    "Answer the questions on the tab “Answer” first.",
                    status=409,
                )
            return self._check(line_id, found, by_hand=True)

    def check_again(self, line_id: str, because: str) -> FitCheck | None:
        """Another part of the app has found something. None when there is no answer to check."""
        try:
            self._projects.require_writable(line_id)
        except ProjectsError:  # archived or deleted
            return None
        with self._one_at_a_time:
            found = self.compare(line_id)
            if found is None:
                return None
            return self._check(line_id, found, by_hand=False, because=because.strip()[:500])

    def _check(
        self, line_id: str, found: Compared, *, by_hand: bool, because: str | None = None
    ) -> FitCheck:
        line = self._projects.get_line(line_id)
        actor = None if by_hand else THE_APP
        before = found.answer.verdict
        estimate, worked_out, advice, problem = None, None, None, None
        try:
            if found.inputs is not None:
                estimate = self._estimates.work_out(line_id, found.inputs)
            worked_out = self._verdicts.work_out(line_id, found.answer.facts.answers, estimate)
            advice = self._advice(line_id, found.inputs)
        except _REFUSALS as refusal:
            estimate, worked_out = None, None
            problem = f"The app could not work out a new answer. {refusal.detail}"
        now = self._now()
        with db.session() as session:
            if estimate is not None:
                self._estimates.keep(estimate, actor)
            verdict = self._verdicts.keep(line_id, worked_out, actor) if worked_out else None
            answer = worked_out.decision.verdict if worked_out else before.verdict
            row = CheckRow(
                id=self._new_id(),
                project_id=line.project_id,
                line_id=line_id,
                checked_at=now,
                by_hand=by_hand,
                changes=[one.model_dump(mode="json") for one in found.changes],
                because=because or None,
                volume_note=found.volume_note,
                problem=problem,
                answer_before=before.verdict.value,
                answer=answer.value,
                verdict_before_id=before.id,
                verdict_id=verdict.id if verdict else None,
                estimate_id=estimate.id if estimate else None,
                advice=advice.model_dump(mode="json") if advice else None,
                seen_at=now if by_hand else None,
                seen_by=self._identity.current().name if by_hand else None,
                note="",
            )
            session.add(row)
            self._audit.record(
                "fit.line_checked",
                "fit_check",
                row.id,
                {
                    "line_id": line_id,
                    "by_hand": by_hand,
                    "changes": ", ".join(one.about.value for one in found.changes) or None,
                    "because": because or None,
                    "verdict_before": before.verdict.value,
                    "verdict": answer.value,
                    "advice": advice.outcome.value if advice else None,
                    "worked": problem is None,
                },
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
            session.flush()
            events.publish(LINE_CHECKED, {"line_id": line_id, "check_id": row.id})
        return _read(row)

    # --- a tuned model that is live

    def _advice(self, line_id: str, inputs: FitEstimateInputs | None) -> FitAdvice | None:
        """None when no tuned model of this line answers real users."""
        versions = self._versions()
        version = versions.live(line_id) if versions else None
        if version is None:
            return None
        line = self._projects.get_line(line_id)
        running, rivals = None, []
        if inputs is not None:
            no_one_time = inputs.model_copy(
                update={"training": FitTrainingInput(runs=0), "other_one_time": None}
            )
            running = self._estimates.preview(line_id, no_one_time).result
            rivals = self._rivals.compare(line_id, inputs).rivals
        return advise(
            Given(
                live=Live(version_id=version.id, name=f"{line.name} {version.name}"),
                running=running,
                serving=_serving(inputs, running) if inputs and running else "",
                volume=inputs.volume if inputs else None,
                volume_note=inputs.volume_note if inputs else "",
                rivals=rivals,
                override=self._reason_to_have_it(line_id),
                today=self._now().date(),
            )
        )

    def _reason_to_have_it(self, line_id: str) -> Override | None:
        """The newest override. It also counts after its end, because the reason stays on the record.
        Only a person can take it back."""
        newest = next(iter(self._overrides.of_line(line_id)), None)
        return None if newest is None or self._overrides.was_ended_by_a_person(newest) else newest

    # --- reading

    def of_line(self, line_id: str, limit: int = _MOST_CHECKS) -> list[FitCheck]:
        """The newest first."""
        query = select(CheckRow).where(CheckRow.line_id == line_id)
        with db.read_session() as session:
            rows = session.scalars(query.order_by(CheckRow.id.desc()).limit(limit)).all()
        return [_read(row) for row in rows]

    def alerts(self, project_id: str) -> list[FitAlert]:
        """At most one for each model line, the newest first."""
        with db.read_session() as session:
            checked = set(
                session.scalars(
                    select(CheckRow.line_id)
                    .where(CheckRow.project_id == project_id, CheckRow.seen_at.is_(None))
                    .distinct()
                )
            )
        found = [
            alert
            for line in self._projects.list_lines(project_id)
            if line.id in checked and (alert := self.alert(line.id)) is not None
        ]
        return sorted(found, key=lambda one: one.since, reverse=True)

    def alert(self, line_id: str) -> FitAlert | None:
        """What is different from what somebody has seen last.

        It compares two states and does not count events. So a price that was changed by mistake and
        then changed back leaves no alert, and another check with the same result adds none."""
        unseen, seen = self._unseen(line_id)
        if not unseen:
            return None
        newest, first = unseen[0], unseen[-1]
        if newest.problem is not None:
            return self._alert(first, newest, "The answer could not be worked out again")
        advice = self._still_live(newest)
        if advice is not None and _is_news(advice, seen.advice if seen else None):
            return self._alert(first, newest, advice.headline, advice)
        if newest.answer is not first.answer_before:
            return self._alert(first, newest, f"The answer is “{NAMES[newest.answer]}” now")
        return None

    def _unseen(self, line_id: str) -> tuple[list[FitCheck], FitCheck | None]:
        """The checks since somebody has looked, the newest first, and the one before them. Whoever
        decides by hand has looked as well."""
        verdict = self._verdicts.latest(line_id)
        expected = verdict.verdict.id if verdict else None
        unseen: list[FitCheck] = []
        for one in self.of_line(line_id):
            if one.seen_at is not None or (one.verdict_id or one.verdict_before_id) != expected:
                return unseen, one
            unseen.append(one)
            expected = one.verdict_before_id
        return unseen, None

    def _alert(
        self, first: FitCheck, newest: FitCheck, headline: str, advice: FitAdvice | None = None
    ) -> FitAlert:
        told = [newest.because] if newest.because else []
        told += [newest.problem] if newest.problem else [one.text for one in newest.changes]
        if newest.answer is not first.answer_before:
            told.append(
                f"The answer was “{NAMES[first.answer_before]}”, and it is "
                f"“{NAMES[newest.answer]}” now."
            )
        return FitAlert(
            check_id=newest.id,
            line_id=newest.line_id,
            line_name=self._projects.get_line(newest.line_id).name,
            since=newest.checked_at,
            headline=headline,
            detail=" ".join(told),
            answer_before=first.answer_before,
            answer=newest.answer,
            advice=advice.outcome if advice else None,
        )

    def _still_live(self, check: FitCheck) -> FitAdvice | None:
        """The advice, unless its version no longer answers real users."""
        versions = self._versions()
        if check.advice is None or versions is None:
            return None
        live = versions.live(check.line_id)
        return check.advice if live is not None and live.id == check.advice.version_id else None

    def see(self, check_id: str, note: str) -> FitCheck:
        """Somebody has read it. The advice stays on the page, and nothing else changes."""
        now, who = self._now(), self._identity.current().name
        with db.session() as session:
            row = session.get(CheckRow, check_id)
            if row is None:
                raise FitError(
                    "check_not_found",
                    "This check does not exist.",
                    "Open the fit check of the model line and look at its history.",
                    status=404,
                )
            unseen = select(CheckRow).where(
                CheckRow.line_id == row.line_id, CheckRow.id <= row.id, CheckRow.seen_at.is_(None)
            )
            for one in session.scalars(unseen):
                one.seen_at, one.seen_by = now, who
            row.note = note.strip() or row.note
            self._audit.record(
                "fit.check_seen",
                "fit_check",
                row.id,
                {"line_id": row.line_id, "verdict": row.answer, "reason": note.strip()[:300]},
                project_id=row.project_id,
                session=session,
            )
            session.flush()
            events.publish(LINE_CHECKED, {"line_id": row.line_id, "check_id": row.id})
            return _read(row)


def _is_news(now: FitAdvice, before: FitAdvice | None) -> bool:
    """That a model pays is only news for somebody who was told the opposite."""
    bad = (FitKeepOutcome.RETIRE, FitKeepOutcome.KEEP_FOR_REASON)
    if before is not None and now.outcome is before.outcome:
        return False
    if now.outcome in bad:
        return True
    return now.outcome is FitKeepOutcome.KEEP and before is not None and before.outcome in bad


def _serving(inputs: FitEstimateInputs, running: FitEstimateResult) -> str:
    """The GPUs of a month in words."""
    price = running.gpu_price
    case = next((one for one in running.cases if one.name is FitCaseName.EXPECTED), None)
    if price is None or case is None:
        return ""
    hour = words.money(price.amount.amount_micros, price.amount.currency)
    hours = words.plain(inputs.serving.hours_per_month)
    text = f"{words.gpus(case.gpus)} at {hour} an hour for {hours} hours"
    other = inputs.serving.other_per_month
    if other is not None and other.amount_micros:
        text += f", and {words.money(other.amount_micros, other.currency)} of other cost"
    return f"{text}. These are the GPUs of the estimate, and not a measured bill."


def _read(row: CheckRow) -> FitCheck:
    return FitCheck(
        id=row.id,
        line_id=row.line_id,
        checked_at=row.checked_at,
        by_hand=row.by_hand,
        changes=[FitWatchedValue.model_validate(one) for one in row.changes],
        because=row.because,
        volume_note=row.volume_note,
        problem=row.problem,
        answer_before=Verdict(row.answer_before),
        answer=Verdict(row.answer),
        verdict_before_id=row.verdict_before_id,
        verdict_id=row.verdict_id,
        estimate_id=row.estimate_id,
        advice=FitAdvice.model_validate(row.advice) if row.advice else None,
        seen_at=row.seen_at,
        seen_by=row.seen_by,
        note=row.note,
    )
