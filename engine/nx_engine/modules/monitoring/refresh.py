"""Rebuilds a model when its documents change or its test fails (MON-4, MON-5, MON-8).

A refresh goes through the steps of ``RefreshStep``, one after the other. ``tick`` takes it as far
as it gets now. What a step has started, such as a training, is stored before the next look, so a
crash or a restart goes on at the same place and starts nothing twice.

It ends with a question to a person. Only a rule that a person has turned on for the model line
lets a candidate go live by itself, and then it has to pass the same tests.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Activity, BudgetRefusedError, Cost, CostScope
from nx_engine.contracts.curation import CurationWork, WorkNotFoundError
from nx_engine.contracts.datasets import (
    DatasetsError,
    DatasetVersion,
    DatasetWork,
    NewRow,
    RowKind,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.evaluation import (
    BlindState,
    Difference,
    Evaluation,
    EvaluationRun,
    Rule,
    RuleResult,
    RuleStatus,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.monitoring import (
    TOPIC_REFRESH,
    AlertKind,
    CaseWatch,
    CheckState,
    LiveCheck,
    Refresh,
    RefreshNote,
    RefreshNotFoundError,
    RefreshNotPossibleError,
    RefreshPlan,
    RefreshRules,
    RefreshRulesNotValidError,
    RefreshState,
    RefreshStep,
    RefreshTrigger,
    RefreshWatch,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import (
    LineEvent,
    ModelLine,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import (
    GateChange,
    GateEvidence,
    GateKind,
    GateOpenError,
    GateRefusedError,
    GateRequest,
    Gates,
    GateState,
    GateSubject,
    Registry,
    Version,
    trained_version,
)
from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    AuditResult,
    OwnWorkError,
    RightRequiredError,
)
from nx_engine.contracts.serving import Serving, ServingError, SwitchRunningError, SwitchState
from nx_engine.contracts.training import (
    AdapterType,
    DatasetRef,
    Method,
    RunSpec,
    RunState,
    StartFrom,
    Training,
    TrainingError,
)
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import JobState
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.errors import detail_of
from nx_engine.modules.monitoring.models import RefreshLineRow, RefreshNoteRow, RefreshRow
from nx_engine.modules.monitoring.ports import Clock, OpenSession, Publish, amount, one_line
from nx_engine.modules.monitoring.refresh_data import Choice, DataParts, RefreshData

_log = logging.getLogger(__name__)

TICK_SECONDS = 30.0
LOOK_EVERY = timedelta(minutes=10)
"""So often the app compares the documents with the live versions (proposed)."""
MOST_TRIES = 3
AGAIN_AFTER = (timedelta(minutes=10), timedelta(hours=1))
"""Before the second and before the third try (proposed)."""
BUDGET_AGAIN = timedelta(hours=1)
PERSON_AGAIN = timedelta(minutes=10)
"""So often the app looks whether a person has done their part, when that takes some reading."""
REGISTERED_WITHIN = timedelta(minutes=10)
MOST_RULES_SHOWN = 3
_BUDGET_PAGE = "/cost"
_RULES = TypeAdapter(RefreshRules)
_ACTOR = TypeAdapter(Actor)
_STEPS = tuple(RefreshStep)
_LOADS = (SwitchState.WAITING, SwitchState.STARTING, SwitchState.CHECKING)
_ENDED_WELL = (RefreshState.CANDIDATE, RefreshState.LIVE, RefreshState.NOT_NEEDED)


# How a step ends


@dataclass(frozen=True, slots=True)
class Go:
    """On to the next step."""

    note: str | None = None


@dataclass(frozen=True, slots=True)
class Busy:
    """Something works on it."""

    says: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Wait:
    """A person, a budget or the clock has to do something first."""

    reason: str
    next_step: str | None
    path: str | None = None
    can_go_on: bool = False
    again_in: timedelta | None = None
    """None: at each tick, because looking costs next to nothing."""
    is_try: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class End:
    state: RefreshState
    reason: str
    next_step: str | None = None
    path: str | None = None


@dataclass(frozen=True, slots=True)
class FromTheBase:
    """The adapter to go on from cannot be used. The dataset is made again, with all rows."""

    why: str


type _Outcome = Go | Busy | Wait | End | FromTheBase


class _StepFailedError(Exception):
    """`forget` has the new values of the row without the work that failed. They are stored in one
    go with the try that they cost, so that a stop in between starts nothing for free."""

    def __init__(
        self, detail: str, next_step: str | None = None, **forget: Mapping[str, str] | None
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step
        self.forget = forget


@dataclass(frozen=True, slots=True, kw_only=True)
class RefreshParts:
    session: OpenSession
    read_session: OpenSession
    projects: Projects
    registry: Registry
    gates: Gates
    evaluation: Evaluation
    training: Training
    serving: Serving
    compute: Compute
    cost: Cost
    data: DataParts
    audit: Audit
    publish: Publish
    clock: Clock
    as_the_app: Callable[[], AbstractContextManager[object]]
    look_at_cases: Callable[[ModelLine], CaseWatch]
    """What the changed documents mean for the test cases, compared now."""
    checks: Callable[[str], Sequence[LiveCheck]]
    """The newest checks of a version."""
    is_stepping_back: Callable[[str], bool]
    """The app went back to an earlier version, and no person has looked yet."""


class Refreshes:
    def __init__(self, parts: RefreshParts, alerts: Alerts) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._data = RefreshData(parts.data)
        self._lock = threading.RLock()
        self._looked_at: datetime | None = None
        self._do: Mapping[RefreshStep, Callable[[RefreshRow], _Outcome]] = {
            RefreshStep.APPROVAL: self._approval,
            RefreshStep.PASSAGES: self._passages,
            RefreshStep.TEST_CASES: self._test_cases,
            RefreshStep.PAIRS: self._pairs,
            RefreshStep.DATASET: self._dataset,
            RefreshStep.TRAINING: self._training,
            RefreshStep.TEST: self._test,
            RefreshStep.RELEASE: self._release,
        }
        self.wake: Callable[[], None] = lambda: None

    # The clockwork

    def tick(self) -> None:
        with self._lock:
            now = self._now()
            if self._looked_at is None or not now - LOOK_EVERY < self._looked_at <= now:
                self._looked_at = now
                for project in self._parts.projects.list_projects():
                    for line in self._parts.projects.list_lines(project.id):
                        try:
                            self._look_at(line)
                        except Exception:  # the page of the line says since when it is not seen
                            _log.exception("The documents of %s could not be compared", line.id)
            for id in self._open_ids():
                self._work(id)

    def _work(self, refresh_id: str) -> None:
        """Takes the steps that can be taken now."""
        while True:
            row = self._row(refresh_id)
            if row.ended_at is not None:
                return
            if row.next_at is not None and row.next_at > self._now() and not row.may_go_on:
                return
            step = RefreshStep(row.step)
            forget: Mapping[str, object] | None = None
            try:
                with self._parts.as_the_app():
                    outcome = self._do[step](row)
            except Exception as error:
                outcome = self._after(error, row)
                if isinstance(error, _StepFailedError):
                    forget = error.forget
            self._settle(refresh_id, step, outcome, forget)
            if not isinstance(outcome, Go | FromTheBase):
                return

    def _after(self, error: Exception, row: RefreshRow) -> _Outcome:
        """What an error means. Only what may work the next time counts as a try."""
        detail = detail_of(error)
        if detail is None:
            _log.exception("The refresh %s had an error", row.id, exc_info=error)
        reason = str(detail or "The app had an error. The log of the engine has more.")
        next_step = getattr(error, "next_step", None)
        if isinstance(error, BudgetRefusedError) or "budget" in str(getattr(error, "code", "")):
            return Wait(
                reason=reason,
                next_step=next_step or "Raise the budget, or wait until it starts again.",
                path=_BUDGET_PAGE,
                again_in=BUDGET_AGAIN,
            )
        if isinstance(error, GateOpenError):
            return Wait(
                reason=reason,
                next_step="Look at the evidence, and decide. The refresh goes on by itself.",
                path=error.screen_path,
                can_go_on=True,
                again_in=PERSON_AGAIN,
            )
        if isinstance(error, VersionNotReadyError):
            return Wait(
                reason=reason,
                next_step=next_step,
                path=f"/datasets/versions/{row.dataset_version_id}",
                can_go_on=True,
                again_in=PERSON_AGAIN,
            )
        if row.tries + 1 >= MOST_TRIES:
            return End(
                state=RefreshState.FAILED,
                reason=f"It failed {MOST_TRIES} times. {reason}",
                next_step=next_step,
                path=row.screen_path,
            )
        return Wait(
            reason=f"{reason} The app tries it again. This was try {row.tries + 1} of {MOST_TRIES}.",
            next_step=next_step,
            again_in=AGAIN_AFTER[row.tries],
            is_try=True,
        )

    def _settle(
        self,
        refresh_id: str,
        step: RefreshStep,
        outcome: _Outcome,
        forget: Mapping[str, object] | None = None,
    ) -> None:
        now = self._now()
        with self._session() as session:
            row = session.get_one(RefreshRow, refresh_id)
            for name, value in (forget or {}).items():
                setattr(row, name, value)
            before = (row.state, row.step, row.reason)
            row.may_go_on = False if not isinstance(outcome, Busy) else row.may_go_on
            row.state, row.next_at, row.can_go_on = RefreshState.RUNNING, None, False
            row.reason = row.next_step = row.screen_path = None
            match outcome:
                case Go(note=note):
                    row.step = _STEPS[_STEPS.index(step) + 1]
                    row.work_id = None
                    if note is not None:
                        self._note(session, row, step, note)
                case Busy(says=says):
                    row.reason = says
                case Wait():
                    row.state = RefreshState.WAITING
                    row.reason, row.next_step = outcome.reason, outcome.next_step
                    row.screen_path, row.can_go_on = outcome.path, outcome.can_go_on
                    row.next_at = None if outcome.again_in is None else now + outcome.again_in
                    row.tries += outcome.is_try
                case FromTheBase(why=why):
                    row.step, row.from_the_start = RefreshStep.DATASET, True
                    row.dataset_version_id, row.has_rows, row.was_checked = None, False, False
                    self._note(session, row, step, why)
                case End():
                    self._end(session, row, outcome)
            session.flush()
            if isinstance(outcome, Wait | End) and (row.state, row.step, row.reason) != before:
                self._note(session, row, step, outcome.reason)
            if (row.state, row.step, row.reason) != before:
                self._tell(row)
            if isinstance(outcome, End):  # all at once: nobody looks at it again after its end
                self._alert(row)
        if isinstance(outcome, End):
            self._log_the_end(row)

    # Automatic starts

    def _look_at(self, line: ModelLine) -> None:
        """Only compares the versions of documents, so it is quick for a large dataset too."""
        version = self._parts.registry.live(line.id)
        if version is None:
            return
        marks = self._data.documents_behind(version)
        now = self._now()
        with self._session() as session:
            row = _line_row(session, line)
            # A document that is as it was has nothing to be remembered.
            row.handled = {id: mark for id, mark in row.handled.items() if id in marks}
            fresh = [id for id, mark in marks.items() if row.handled.get(id) != mark]
            row.changed_count = len(fresh)
            row.changed_since = (row.changed_since or now) if fresh else None
            row.looked_at = now
        if not self.rules(line.id).is_automatic or line.is_archived:
            return
        if self._open(line.id) is not None or self._parts.is_stepping_back(line.id):
            return
        due = self._due(line.id, version)
        if due is not None and due[0] <= now:
            _, trigger, detail = due
            self._begin(line, version, trigger=trigger, detail=detail, actor=THE_APP)

    def _due(self, line_id: str, version: Version) -> tuple[datetime, RefreshTrigger, str] | None:
        """When the next one starts by itself, and why."""
        rules = self.rules(line_id)
        with self._read() as session:
            row = session.get(RefreshLineRow, line_id)
            last = session.scalars(
                select(RefreshRow.started_at)
                .where(RefreshRow.line_id == line_id)
                .order_by(RefreshRow.id.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        earliest = last + timedelta(days=rules.days_between) if last is not None else None
        ended = (it for it in self._parts.checks(version.id) if it.ended_at is not None)
        check = next((it for it in ended if it.state in (CheckState.FINE, CheckState.WORSE)), None)
        if check is not None and check.state is CheckState.WORSE and check.id != row.handled_check:
            at = check.ended_at or self._now()
            what = " ".join(it.title + "." for it in check.findings[:MOST_RULES_SHOWN])
            detail = f"{version.name} failed its test. {what}".strip()
            return max(at, earliest or at), RefreshTrigger.TEST, detail
        if row.changed_since is not None:
            at = row.changed_since + timedelta(hours=rules.wait_hours)
            detail = f"{amount(row.changed_count, 'document')} behind {version.name} changed."
            return max(at, earliest or at), RefreshTrigger.DOCUMENTS, detail
        return None

    def _begin(
        self,
        line: ModelLine,
        version: Version,
        *,
        trigger: RefreshTrigger,
        detail: str,
        actor: Actor,
        from_the_start: bool = False,
        without: Collection[str] = (),
        without_rows: Collection[str] = (),
    ) -> str:
        rules, marks = self.rules(line.id), self._data.documents_behind(version)
        checks = self._parts.checks(version.id)
        by_hand = trigger is RefreshTrigger.PERSON
        with self._session() as session:
            seen = _line_row(session, line)
            # The same changes and the same failed test never start a second one by themselves.
            seen.handled, seen.changed_since, seen.changed_count = dict(marks), None, 0
            seen.handled_check = checks[0].id if checks else seen.handled_check
            row = RefreshRow(
                id=new_id(),
                line_id=line.id,
                project_id=line.project_id,
                trigger=trigger,
                trigger_detail=detail,
                started_by=_ACTOR.dump_python(actor, mode="json"),
                from_version_id=version.id,
                from_version_name=version.name,
                from_the_start=from_the_start,
                without=sorted(without),
                without_rows=sorted(without_rows),
                keep_percent=rules.keep_percent,
                state=RefreshState.RUNNING,
                step=RefreshStep.PASSAGES if by_hand else RefreshStep.APPROVAL,
                reason=None,
                next_step=None,
                screen_path=None,
                can_go_on=False,
                may_go_on=False,
                tries=0,
                next_at=None,
                gate_id=None,
                work_id=None,
                dataset_version_id=None,
                has_rows=False,
                was_checked=False,
                goes_on=None,
                run_id=None,
                tried_runs=[],
                version_id=None,
                exams={},
                evaluation_run_id=None,
                switch_id=None,
                started_at=self._now(),
                ended_at=None,
            )
            session.add(row)
            session.flush()
            who = f"{actor.name} started it" if by_hand else "The app started it"
            self._note(session, row, RefreshStep(row.step), f"{who}: {detail}" if detail else who)
            self._record(
                session,
                "monitoring.refresh_started",
                row,
                {
                    "trigger": trigger.value,
                    "from_version": version.name,
                    "from_the_start": from_the_start,
                    "documents_left_out": len(row.without),
                    "reason": one_line(detail) or None,
                },
                actor,
            )
            self._tell(row)
        self._write_run_log(
            row, f"A refresh of {version.name} started.", Outcome.STARTED, detail or None
        )
        return row.id

    # The steps

    def _approval(self, row: RefreshRow) -> _Outcome:
        gates = self._parts.gates
        if row.gate_id is None:
            choice = self._choose(row)
            if not choice.is_something_new and not choice.rows_out:
                if row.trigger == RefreshTrigger.DOCUMENTS:
                    return End(state=RefreshState.NOT_NEEDED, reason=_all_hold(choice))
                return Wait(
                    reason=f"{row.trigger_detail} There is nothing new to learn from yet.",
                    next_step="Write rows for what failed in a dataset of this model line, and "
                    "freeze it. The refresh goes on by itself.",
                    path="/datasets",
                    again_in=PERSON_AGAIN,
                )
            request = self._question(row, choice)
            if gates.check_gate(request).is_allowed:
                gates.require(request)
                return Go("The gate for automatic refreshes is off, so nobody was asked.")
            row.gate_id = gates.open_gate(request, actor=THE_APP).id
            self._keep(row.id, gate_id=row.gate_id)
        gate = gates.get_gate(row.gate_id)
        path = f"/registry/gates/{gate.id}"
        if gate.state is GateState.OPEN:
            return Wait(
                reason="A person has to allow this refresh first, because it costs time and money.",
                next_step="Look at what it would do, and decide.",
                path=path,
            )
        decision = gate.decision
        if decision is None:
            reason = "The question was withdrawn."
            return End(state=RefreshState.CANCELLED, reason=reason, path=path)
        said = f"by {decision.decided_by.name}: {decision.reason}"
        if gate.state is GateState.REFUSED:
            return End(state=RefreshState.CANCELLED, reason=f"Refused {said}", path=path)
        return Go(f"Allowed {said}")

    def _question(self, row: RefreshRow, choice: Choice) -> GateRequest:
        line = self._parts.projects.get_line(row.line_id)
        name = f"{line.name}, refresh of {row.from_version_name}"
        rules = self.rules(row.line_id)
        start, why = self._start_from(row, choice)
        percent = row.keep_percent if start is not None else 100
        return GateRequest(
            kind=GateKind.REFRESH,
            project_id=row.project_id,
            title=f"Refresh {line.name}",
            subjects=(GateSubject(type="refresh", id=row.id, name=name, version=row.id),),
            line_id=row.line_id,
            changes=(
                GateChange(
                    what="A new candidate is trained",
                    before=row.from_version_name,
                    after=f"A candidate that goes on from {row.from_version_name}"
                    if start is not None
                    else "A candidate from the base model",
                ),
                GateChange(
                    what="Live version",
                    before=row.from_version_name,
                    after="The candidate, once it passed its tests. Nobody is asked again"
                    if rules.goes_live_alone
                    else "Stays the same until a person decides",
                ),
            ),
            evidence=(
                GateEvidence(label="Why", value=row.trigger_detail),
                GateEvidence(
                    label="Changed documents",
                    value=f"{len(choice.documents):,} of {choice.documents_total:,}",
                    screen_path=_page(row.line_id),
                ),
                GateEvidence(label="Rows that do not hold any more", value=f"{choice.rows_out:,}"),
                GateEvidence(label="New rows", value=f"{choice.rows_new:,}"),
                GateEvidence(label="New passages without a row", value=f"{len(choice.passages):,}"),
                GateEvidence(
                    label="Earlier rows that are trained again",
                    value=f"{choice.kept(percent):,} of {choice.rows_total:,}",
                ),
                GateEvidence(label="Start", value=why),
            ),
            screen_path=_page(row.line_id),
        )

    def _test_cases(self, row: RefreshRow) -> _Outcome:
        """An old case would mark a right answer as wrong, so these come before the training."""
        if row.may_go_on:
            return Go("Somebody said that the test cases can stay as they are.")
        found = self._parts.look_at_cases(self._parts.projects.get_line(row.line_id))
        if found.problem is not None:
            raise _StepFailedError(f"The test cases could not be compared. {found.problem}")
        said = []
        if found.to_decide:
            said.append(
                f"{amount(found.to_decide, 'test case')} {_verb(found.to_decide, 'rests', 'rest')} "
                "on something that has changed. An old case would mark a right answer as wrong."
            )
        if found.to_apply:
            said.append(
                f"{amount(found.to_apply, 'decision')} {_verb(found.to_apply, 'is', 'are')} not "
                "in the test set yet."
            )
        if found.blind_cases:
            said.append(
                f"{amount(found.blind_cases, 'blind case')} "
                f"{_verb(found.blind_cases, 'rests', 'rest')} on something that has changed. "
                "Somebody who may open blind cases has to look at them."
            )
        if said:
            return Wait(
                reason=" ".join(said),
                next_step="Open the suggestions, and decide about each one.",
                path=f"/monitoring/lines/{row.line_id}/test-cases",
                can_go_on=True,
                again_in=PERSON_AGAIN,
            )
        if found.only_wording:
            count = found.only_wording
            return Go(
                f"Only the wording changed behind {amount(count, 'test case')}, so "
                f"{_verb(count, 'it stays as it is', 'they stay as they are')}."
            )
        return Go("No test case rests on what changed.")

    def _passages(self, row: RefreshRow) -> _Outcome:
        choice = self._choose(row)
        said = (
            f"{len(choice.documents):,} of {amount(choice.documents_total, 'document')} behind "
            f"{row.from_version_name} changed. {choice.rows_out:,} of "
            f"{amount(choice.rows_total, 'row')} {'does' if choice.rows_out == 1 else 'do'} not "
            "hold any more. The other rows stay as they are, and are not made again."
        )
        if not choice.uncut or row.may_go_on:
            return Go(said)
        curation = self._parts.data.curation
        if row.work_id is None:
            row.work_id = curation.bring_up_to_date(row.project_id)
            self._keep(row.id, work_id=row.work_id)
        path = f"/curation?tab=chunks&project={row.project_id}"
        try:
            work = curation.work(row.work_id)
        except WorkNotFoundError:  # it ended long ago
            work = None
        if work and (pause := self._follow_work(row, work, "The changed documents are cut", path)):
            return pause
        left = len(self._choose(row).uncut)
        if not left:
            return self._passages(row)
        one, them = ("it", "it") if left == 1 else ("they", "them")
        return Wait(
            reason=f"{amount(left, 'changed document')} {_have(left)} no new passages yet, although "
            f"the documents were cut. Perhaps {one} {_verb(left, 'waits', 'wait')} for a decision, "
            "for example about personal data.",
            next_step=f"Open “Curation”, decide about {them}, and cut the documents again. The "
            f"refresh goes on by itself. With “Go on” it does without {them}.",
            path=path,
            can_go_on=True,
            again_in=PERSON_AGAIN,
        )

    def _pairs(self, row: RefreshRow) -> _Outcome:
        choice = self._choose(row)
        if row.may_go_on or not choice.passages:
            return Go()
        count = len(choice.passages)
        datasets = self._parts.data.datasets
        if row.work_id is None:
            draft = self._draft(row)
            like = choice.version.datasets[0].dataset_version_id
            passages = [it.id for it in choice.passages]
            try:
                row.work_id = datasets.start_pairs(
                    draft.id, chunk_ids=passages, like_version_id=like
                )
            except DatasetsError as error:
                # For example because people wrote all rows so far, or the teacher is not allowed.
                return Wait(
                    reason=f"{amount(count, 'new passage')} {_have(count)} no rows yet. "
                    f"{error.detail}",
                    next_step="Let a teacher write pairs for them in “Datasets”, or write them "
                    "yourself, and freeze that version. The refresh goes on by itself. With “Go "
                    "on” it does without them.",
                    path="/datasets",
                    can_go_on=True,
                    again_in=PERSON_AGAIN,
                )
            self._keep(row.id, work_id=row.work_id)
        path = f"/datasets/versions/{row.dataset_version_id}"
        pause = self._follow_work(row, datasets.work(row.work_id), "A teacher writes pairs", path)
        return pause or Go(f"{amount(count, 'new passage')} got new rows.")

    def _follow_work(
        self, row: RefreshRow, work: CurationWork | DatasetWork, says: str, path: str
    ) -> Busy | Wait | None:
        """A job of another module. None when it is done."""
        if work.state is JobState.SUCCEEDED:
            return None
        if work.state in (JobState.QUEUED, JobState.RUNNING):
            count = f" ({work.done:,} of {work.total:,})" if work.total else ""
            return Busy(" ".join(filter(None, [f"{says}{count}.", work.problem])))
        if work.state is JobState.PAUSED:  # a new one would do, and pay for, the same work again
            return Wait(
                reason=f"{says}, but this is paused. {work.problem or ''}".strip(),
                next_step=work.next_step
                or "Let it go on there. The refresh then goes on by itself.",
                path=path,
                can_go_on=True,
                again_in=PERSON_AGAIN,
            )
        raise _StepFailedError(
            work.problem or "The job did not end well.", work.next_step, work_id=None
        )

    def _dataset(self, row: RefreshRow) -> _Outcome:
        datasets = self._parts.data.datasets
        if not row.has_rows:
            choice = self._choose(row)
            draft = None if row.dataset_version_id is None else self._draft(row)
            written = 0 if draft is None else draft.row_count
            if not (written or choice.rows_new or choice.rows_out or row.from_the_start):
                return End(state=RefreshState.NOT_NEEDED, reason=_all_hold(choice))
            is_new = bool(written or choice.rows_new)
            start, why = self._start_from(row, choice, is_new=is_new)
            percent = row.keep_percent if start is not None else 100
            draft = draft or self._draft(row)
            there = {it.content_digest for it in datasets.iter_rows(draft.id)}
            datasets.add_rows(draft.id, _missing(self._data.rows(choice, percent), there))
            draft = datasets.get_version(draft.id)
            if not draft.row_count:
                raise _StepFailedError(
                    "No row is left to train on.",
                    "Write new rows in a dataset of this model line, and freeze it.",
                )
            self._keep(row.id, has_rows=True, goes_on=start is not None)
            with self._session() as session:
                self._note(
                    session,
                    session.get_one(RefreshRow, row.id),
                    RefreshStep.DATASET,
                    f"The dataset has {amount(draft.row_count, 'row')}. "
                    f"{choice.kept(percent):,} of the {choice.rows_total:,} earlier ones are in "
                    f"it, so that the model does not forget. {why}",
                )
        draft = datasets.get_version(row.dataset_version_id or "")
        if draft.state is VersionState.FROZEN:
            return Go()
        result = datasets.support_result(draft.id)
        if result.waiting and not result.is_running:
            if row.was_checked:
                self._keep(row.id, was_checked=False)
                raise _StepFailedError(
                    result.problem or "Some rows could not be compared with their passages.",
                    result.next_step,
                )
            datasets.start_support_check(draft.id)
            self._keep(row.id, was_checked=True)
            result = datasets.support_result(draft.id)
        if result.waiting or result.is_running:
            return Busy("The rows are compared with their passages.")
        frozen = datasets.freeze(draft.id)
        self._keep(row.id, dataset_version_id=frozen.id)
        return Go(f"“{frozen.dataset_name}” is frozen, with {amount(frozen.row_count, 'row')}.")

    def _draft(self, row: RefreshRow) -> DatasetVersion:
        datasets = self._parts.data.datasets
        if row.dataset_version_id is not None:
            return datasets.get_version(row.dataset_version_id)
        line = self._parts.projects.get_line(row.line_id)
        draft = datasets.create_draft(
            project_id=row.project_id,
            name=f"{line.name}, refresh of {row.started_at:%Y-%m-%d}",
            line_id=row.line_id,
        )
        row.dataset_version_id = draft.id
        self._keep(row.id, dataset_version_id=draft.id)
        return draft

    def _training(self, row: RefreshRow) -> _Outcome:
        training = self._parts.training
        if row.run_id is None:
            dataset = self._parts.data.datasets.get_version(row.dataset_version_id or "")
            run = self._already_launched(row, dataset)
            if run is None:
                spec = self._spec(row, dataset)
                self._ask_first(row, dataset, spec)
                try:
                    run = training.launch(spec, project_id=row.project_id, line_id=row.line_id)
                except TrainingError as error:
                    if spec.start_from is None or not error.code.startswith("training.adapter_"):
                        raise
                    return FromTheBase(
                        f"{error.detail} So the training starts from the base model, and needs "
                        "all rows that still hold."
                    )
            row.run_id = run.id
            with self._session() as session:
                kept = session.get_one(RefreshRow, row.id)
                kept.run_id, kept.tried_runs = run.id, [*kept.tried_runs, run.id]
                self._parts.audit.record(
                    "monitoring.refresh_trained",
                    "training_run",
                    run.id,
                    {"refresh_id": row.id, "dataset_version_id": dataset.id},
                    category=AuditCategory.JOB,
                    project_id=row.project_id,
                    actor=_ACTOR.validate_python(row.started_by),
                    session=session,
                )
        run = training.get_run(row.run_id)
        path = f"/training/runs/{run.id}"
        match run.state:
            case RunState.QUEUED | RunState.RUNNING:
                return Busy(
                    "The training waits for its turn."
                    if run.state is RunState.QUEUED
                    else "The candidate is trained."
                )
            case RunState.PAUSED:
                return Wait(
                    reason=run.reason or "Somebody paused the training.",
                    next_step=run.next_step or "Open the training, and let it go on.",
                    path=path,
                )
            case RunState.CANCELLED:
                reason = "Somebody stopped the training."
                return End(state=RefreshState.CANCELLED, reason=reason, path=path)
            case RunState.FAILED:
                raise _StepFailedError(
                    run.reason or "The training failed.", run.next_step, run_id=None
                )
        version = self._parts.registry.find_by_run(run.id)
        if version is None:
            if run.ended_at is None or self._now() - run.ended_at < REGISTERED_WITHIN:
                return Busy("The result of the training is signed.")
            raise _StepFailedError(
                "The training ended well, and no version was made from it.",
                "Open the training run, and look at its result.",
            )
        self._keep(row.id, version_id=version.id)
        return Go(f"The candidate is {version.name}.")

    def _ask_first(self, row: RefreshRow, dataset: DatasetVersion, spec: RunSpec) -> None:
        """What would refuse the training. One that was refused stays in the list of runs as a
        failed one, and a refresh that waits would add another at each look."""
        self._parts.data.datasets.require_trainable(dataset.id)
        if row.screen_path != _BUDGET_PAGE:
            return
        cost = self._parts.compute.estimate(spec.model_dump(mode="json", by_alias=True)).cost
        is_known = cost.high_micros is not None and cost.currency is not None
        self._parts.cost.check_budget(
            CostScope(activity=Activity.TRAINING, project_id=row.project_id, line_id=row.line_id),
            Money(cost.high_micros or 0, cost.currency or "") if is_known else Money.zero("USD"),
        ).require()

    def _already_launched(self, row: RefreshRow, dataset: DatasetVersion) -> Any:
        """The engine stopped between the start of a training and the note about it. Only this
        refresh trains on this dataset. One that failed is started again."""
        for run in self._parts.training.list_runs(row.line_id):
            uses = {stage.dataset.version_id for stage in run.spec.stages}
            is_known = run.id in row.tried_runs or run.state is RunState.FAILED
            if dataset.id in uses and not is_known:
                return run
        return None

    def _spec(self, row: RefreshRow, dataset: DatasetVersion) -> RunSpec:
        """The same choices as for the version it refreshes, with the new rows."""
        version = self._parts.registry.get(row.from_version_id)
        was = self._parts.training.get_run(self._run_of(version)).spec
        ref = DatasetRef(version_id=dataset.id, digest=dataset.digest or "")
        stages = tuple(
            stage.model_copy(update={"dataset": ref})
            for stage in was.stages
            if _needs(stage.method) in dataset.kinds
        )
        if not stages:
            raise _StepFailedError(
                f"The rows do not fit the method with which {version.name} was trained.",
                "Write rows of the same kind, or train a new version by hand.",
            )
        start = self._adapter_of(version)[0] if row.goes_on else None
        line = self._parts.projects.get_line(row.line_id)
        new = was.model_copy(
            update={
                "name": f"{line.name[:150]}, refresh of {version.name}",
                "start_from": start,
                "stages": stages,
            }
        )
        return RunSpec.model_validate(new.model_dump(by_alias=True))

    def _start_from(
        self, row: RefreshRow, choice: Choice, *, is_new: bool | None = None
    ) -> tuple[StartFrom | None, str]:
        return self._start(
            choice,
            from_the_start=row.from_the_start,
            is_new=choice.is_something_new if is_new is None else is_new,
        )

    def _start(
        self, choice: Choice, *, from_the_start: bool, is_new: bool
    ) -> tuple[StartFrom | None, str]:
        """Where the training begins, and why there."""
        if from_the_start:
            return None, (
                "The training starts from the base model, and not from the live version. A model "
                "that goes on does not forget what it has learnt."
            )
        if not is_new:
            return None, (
                "The training starts from the base model, because there are no new rows, and "
                "only a new start leaves the old ones out."
            )
        start, why = self._adapter_of(choice.version)
        if start is None:
            return None, f"The training starts from the base model, because {why}"
        return start, f"The training goes on from {choice.version.name}."

    def _adapter_of(self, version: Version) -> tuple[StartFrom | None, str]:
        whole = f"{version.name} is a whole model, and a training goes on only from an adapter."
        if not version.is_adapter:
            return None, whole
        run_id = self._run_of(version)
        run = self._parts.training.get_run(run_id)
        if run.spec.adapter.type is AdapterType.NONE:
            return None, whole
        record = self._parts.training.record(run_id)
        if record is None or record.adapter is None:
            return None, f"the result of the training of {version.name} is not there any more."
        return StartFrom(run_id=run_id, adapter_digest=record.adapter.digest), ""

    def _run_of(self, version: Version) -> str:
        """No run trained a build with fewer bits, so it is the one of its original."""
        return trained_version(version, self._parts.registry.get).run_id

    def _test(self, row: RefreshRow) -> _Outcome:
        """The normal gate. First without the blind part, because a look at it is used up even by
        a candidate that is worse."""
        evaluation = self._parts.evaluation
        version_id = row.version_id or ""
        if row.may_go_on:
            return Go("Somebody asked for the release before the tests were complete.")
        test_set = self._deciding(row)
        if test_set is None:
            return Wait(
                reason="This model line has no test set, so nobody knows whether the candidate "
                "is better.",
                next_step="Make a test set in “Evaluation”. The refresh goes on by itself.",
                path="/evaluation",
                again_in=PERSON_AGAIN,
            )
        run = self._exam(row, test_set, "open")
        if not isinstance(run, EvaluationRun):
            return run
        self._keep(row.id, evaluation_run_id=run.id)
        worse = _why_worse(run, evaluation.assess(run.id).rules)
        if worse is not None:
            return self._is_worse(row, worse, run.id)
        needs_blind = test_set.blind_state is BlindState.BLIND and (
            "blind" in row.exams or self._lacks(version_id, Rule.BLIND_SET)
        )
        if needs_blind:
            run = self._exam(row, test_set, "blind")
            if not isinstance(run, EvaluationRun):
                return run
            self._keep(row.id, evaluation_run_id=run.id)
        for rule, kind in (
            (Rule.SAFETY, TestSetKind.SAFETY),
            (Rule.GENERAL_SKILLS, TestSetKind.GENERAL),
        ):
            if self._lacks(version_id, rule):
                for more in evaluation.list_test_sets(row.line_id):
                    if more.kind is kind:
                        done = self._exam(row, more, more.id)
                        if not isinstance(done, EvaluationRun):
                            return done
        gate = evaluation.gate(version_id)
        if gate.passed:
            return Go(f"The candidate passed its tests. {gate.summary}")
        if any(rule.status is RuleStatus.FAILED for rule in gate.rules):
            return self._is_worse(row, _words(gate.rules) or gate.summary, gate.run_id or run.id)
        return Wait(
            reason=f"The tests of the candidate are not complete. {gate.summary}",
            next_step=f"{gate.next_step} With “Go on” a person decides without it.",
            path=f"/evaluation/runs/{gate.run_id or run.id}",
            can_go_on=True,
            again_in=PERSON_AGAIN,
        )

    def _is_worse(self, row: RefreshRow, why: str, run_id: str) -> End:
        name = self._parts.registry.get(row.version_id or "").name
        return End(
            state=RefreshState.WORSE,
            reason=f"{name} is not good enough, so {row.from_version_name} stays live. {why}",
            next_step="Look at the cases that fail now, and add rows for them.",
            path=f"/evaluation/runs/{run_id}",
        )

    def _deciding(self, row: RefreshRow) -> TestSet | None:
        """The test set that decides about releases."""
        evaluation = self._parts.evaluation
        for version_id in (row.version_id, row.from_version_id):
            id = evaluation.gate(version_id or "").test_set_id
            if id is not None:
                return evaluation.get_test_set(id)
        sets = evaluation.list_test_sets(row.line_id)
        return next((it for it in sets if it.kind is TestSetKind.QUALITY), None)

    def _lacks(self, version_id: str, rule: Rule) -> bool:
        return any(
            it.rule is rule and it.status in (RuleStatus.NOT_MEASURED, RuleStatus.WARNING)
            for it in self._parts.evaluation.gate(version_id).rules
        )

    def _exam(self, row: RefreshRow, test_set: TestSet, key: str) -> EvaluationRun | _Outcome:
        """One test run of the candidate. It comes back when it has ended well."""
        evaluation = self._parts.evaluation
        run_id = row.exams.get(key)
        if run_id is None:
            run = evaluation.run(
                test_set.id,
                Subject.version(row.version_id or ""),
                include_blind=key == "blind",
                trigger="A refresh",
                idempotency_key=f"refresh:{row.id}:{key}:{row.version_id}:{row.tries}",
            )
            run_id = run.id
            row.exams = row.exams | {key: run_id}
            self._keep(row.id, exams=row.exams)
        run = evaluation.get_run(run_id)
        path = f"/evaluation/runs/{run.id}"
        match run.state:
            case TestState.SUCCEEDED:
                return run
            case TestState.QUEUED | TestState.RUNNING:
                return Busy(
                    f"The candidate is tested ({run.cases_done:,} of {run.cases_total:,} cases)."
                )
            case TestState.PAUSED:
                return Wait(
                    reason=run.failure_reason or "Somebody paused the test.",
                    next_step="Open the test, and let it go on.",
                    path=path,
                )
            case TestState.CANCELLED:
                reason = "Somebody stopped the test of the candidate."
                return End(state=RefreshState.CANCELLED, reason=reason, path=path)
        raise _StepFailedError(
            run.failure_reason or "The test of the candidate failed.",
            "Look at the test run.",
            exams={it: id for it, id in row.exams.items() if it != key},
        )

    def _release(self, row: RefreshRow) -> _Outcome:
        registry, version_id = self._parts.registry, row.version_id or ""
        name = registry.get(version_id).name
        page = f"/registry/versions/{version_id}"
        why_asked = ""
        if row.switch_id is None and (allowed_by := self._allowed_by(row.line_id)) is not None:
            rules = self.rules(row.line_id)
            reason = f"{allowed_by.name} had allowed this for the model line: {rules.alone_reason}"
            try:
                registry.release_by_rule(version_id, allowed_by=allowed_by, reason=reason)
            except (GateRefusedError, OwnWorkError, RightRequiredError) as error:
                why_asked = f" The app could not do it alone. {getattr(error, 'detail', error)}"
            else:
                try:
                    switch = self._parts.serving.switch(row.line_id, version_id, reason=reason)
                except SwitchRunningError:
                    raise  # it ends soon
                except ServingError as error:
                    return _cannot_take_over(name, error.detail, error.next_step)
                row.switch_id = switch.id
                self._keep(row.id, switch_id=switch.id)
        if row.switch_id is not None:
            switch = self._parts.serving.get_switch(row.switch_id)
            if switch.state in _LOADS:
                return Busy(f"{name} starts beside {row.from_version_name}.")
            if switch.state is SwitchState.DONE:
                reason = f"{name} is live. It passed its tests, and nobody was asked."
                return End(state=RefreshState.LIVE, reason=reason, path=page)
            return _cannot_take_over(name, switch.reason, None)
        try:
            gate = registry.ask_release(version_id)
        except GateRefusedError as error:
            return End(
                state=RefreshState.CANDIDATE,
                reason=f"{name} is ready. {error.detail}",
                next_step=error.next_step,
                path=page,
            )
        return End(
            state=RefreshState.CANDIDATE,
            reason=f"{name} is ready, and waits for a decision about its release.{why_asked}",
            next_step="Look at the evidence, and decide.",
            path=f"/registry/gates/{gate.id}",
        )

    # The end

    def _end(self, session: Session, row: RefreshRow, end: End) -> None:
        row.state, row.ended_at = end.state, self._now()
        row.reason, row.next_step, row.screen_path = end.reason, end.next_step, end.path
        failed = end.state in (RefreshState.FAILED, RefreshState.WORSE)
        self._record(
            session,
            "monitoring.refresh_ended",
            row,
            {
                "state": end.state.value,
                "version_id": row.version_id,
                "run_id": row.run_id,
                "tries": row.tries,
                "reason": one_line(end.reason),
            },
            THE_APP,
            AuditResult.FAILED if failed else AuditResult.SUCCEEDED,
        )

    def _alert(self, row: RefreshRow) -> None:
        state = RefreshState(row.state)
        name = self._line_name(row.line_id)
        if state in (RefreshState.FAILED, RefreshState.WORSE):
            self._alerts.raise_alert(
                Problem(
                    kind=AlertKind.REFRESH_FAILED,
                    title=f"The refresh of {name} failed"
                    if state is RefreshState.FAILED
                    else f"The refresh of {name} gave no better version",
                    detail=row.reason or "",
                    next_step=row.next_step or "Open the refresh, and look at its log.",
                    line_id=row.line_id,
                )
            )
        elif state in _ENDED_WELL:
            self._alerts.end(row.line_id, [AlertKind.REFRESH_FAILED], "A later refresh ended well.")

    def _log_the_end(self, row: RefreshRow) -> None:
        state = RefreshState(row.state)
        said = {
            RefreshState.CANDIDATE: "has a candidate",
            RefreshState.LIVE: "went live",
            RefreshState.NOT_NEEDED: "was not needed",
            RefreshState.WORSE: "gave no better version",
            RefreshState.FAILED: "failed",
            RefreshState.CANCELLED: "was stopped",
        }[state]
        outcome = {
            RefreshState.FAILED: Outcome.FAILED,
            RefreshState.CANCELLED: Outcome.CANCELLED,
        }.get(state, Outcome.SUCCEEDED)
        summary = f"The refresh of {row.from_version_name} {said}."
        self._write_run_log(row, summary, outcome, row.reason)

    # What a person does

    def start(
        self,
        line_id: str,
        *,
        reason: str,
        from_the_start: bool,
        without_documents: Collection[str],
        without_rows: Collection[str] = (),
        actor: Actor,
    ) -> Refresh:
        line = self._parts.projects.require_writable(line_id)
        plan = self.plan(
            line,
            from_the_start=from_the_start,
            without_documents=without_documents,
            without_rows=without_rows,
        )
        if plan.problem is not None:
            raise RefreshNotPossibleError(plan.problem, next_step=plan.next_step or _LOOK_AT_IT)
        with self._lock:
            if self._open(line_id) is not None:
                raise RefreshNotPossibleError(_RUNS, next_step=_LOOK_AT_IT)
            version = self._parts.registry.get(plan.version_id or "")
            id = self._begin(
                line,
                version,
                trigger=RefreshTrigger.PERSON,
                detail=reason.strip(),
                actor=actor,
                from_the_start=from_the_start,
                without=without_documents,
                without_rows=without_rows,
            )
        self.wake()
        return self.get(id)

    def go_on(self, refresh_id: str, *, actor: Actor) -> Refresh:
        with self._lock, self._session() as session:
            row = session.get(RefreshRow, refresh_id)
            if row is None:
                raise RefreshNotFoundError
            if not row.can_go_on:
                raise RefreshNotPossibleError(
                    "This refresh does not wait for you.",
                    next_step="Load the page again, and look at what it does.",
                )
            row.may_go_on = True
            self._note(
                session, row, RefreshStep(row.step), f"{actor.name} let it go on: {row.reason}"
            )
            self._record(
                session,
                "monitoring.refresh_went_on",
                row,
                {"step": row.step, "waited_for": one_line(row.reason or "")},
                actor,
            )
        self.wake()
        return self.get(refresh_id)

    def look_again(self, _events: object = None) -> None:
        """Somebody decided about something, or froze a dataset. A refresh may wait for just
        that."""
        waits = select(RefreshRow).where(
            RefreshRow.ended_at.is_(None),
            or_(
                RefreshRow.screen_path.startswith("/registry/gates/"),
                RefreshRow.screen_path.startswith("/datasets"),
            ),
        )
        with self._session() as session:
            for row in session.scalars(waits):
                row.next_at = None
        self.wake()

    def cancel(self, refresh_id: str, *, reason: str, actor: Actor) -> Refresh:
        with self._lock:
            row = self._row(refresh_id)
            if row.ended_at is not None:
                return self.get(refresh_id)
            said = f"{actor.name} stopped it. {reason.strip()}".strip()
            self._settle(
                refresh_id,
                RefreshStep(row.step),
                End(state=RefreshState.CANCELLED, reason=said, path=row.screen_path),
            )
            for stop in self._what_runs(row, said):
                try:
                    stop()
                except Exception:  # it has ended by itself in this moment
                    _log.info("A part of the refresh %s had ended already", refresh_id)
        return self.get(refresh_id)

    def _what_runs(self, row: RefreshRow, reason: str) -> Iterable[Callable[[], object]]:
        parts = self._parts
        if row.gate_id is not None and row.step == RefreshStep.APPROVAL:
            gate_id = row.gate_id
            yield lambda: parts.gates.withdraw_gate(gate_id, reason=reason, actor=THE_APP)
        if row.run_id is not None and row.version_id is None:
            run_id = row.run_id
            yield lambda: parts.training.cancel(run_id)
        for exam_id in row.exams.values():
            yield lambda exam_id=exam_id: parts.evaluation.cancel_run(exam_id)  # type: ignore[misc]

    # What the screens show

    def plan(
        self,
        line: ModelLine,
        *,
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
        without_rows: Collection[str] = (),
    ) -> RefreshPlan:
        version = self._parts.registry.live(line.id)
        if version is None:
            return _no_plan(
                line.id, "No version is live.", "Release a version. Until then train a new one."
            )
        try:
            self._parts.training.get_run(self._run_of(version))
        except TrainingError:
            return _no_plan(
                line.id,
                f"The app does not know how {version.name} was trained, so it cannot repeat it.",
                "Train a new version by hand.",
                version,
            )
        choice = self._data.choose(
            version, seed=version.id, without=without_documents, without_rows=without_rows
        )
        start, why = self._start(
            choice, from_the_start=from_the_start, is_new=choice.is_something_new
        )
        kept = choice.kept(self.rules(line.id).keep_percent if start is not None else 100)
        problem = next_step = None
        if self._open(line.id) is not None:
            problem, next_step = _RUNS, _LOOK_AT_IT
        elif not (choice.is_something_new or choice.rows_out or from_the_start):
            problem = _all_hold(choice)
            next_step = "Add rows to a dataset of this model line and freeze it, or start again "
            next_step += "from the base model."
        elif not (kept or choice.is_something_new):
            problem = "No row is left to train on."
            next_step = "Write new rows in a dataset of this model line, and freeze it."
        return RefreshPlan(
            line_id=line.id,
            version_id=version.id,
            version_name=version.name,
            documents=choice.documents,
            documents_total=choice.documents_total,
            rows_total=choice.rows_total,
            rows_of_changed=choice.rows_of_changed,
            rows_out=choice.rows_out,
            rows_new=choice.rows_new,
            rows_kept=kept,
            passages_new=len(choice.passages),
            documents_uncut=len(choice.uncut),
            goes_on=start is not None,
            start_reason=why,
            problem=problem,
            next_step=next_step,
        )

    def watch(self, line: ModelLine) -> RefreshWatch:
        rules, open_ = self.rules(line.id), self._open(line.id)
        with self._read() as session:
            seen = session.get(RefreshLineRow, line.id)
            last = session.scalars(
                select(RefreshRow)
                .where(RefreshRow.line_id == line.id, RefreshRow.ended_at.is_not(None))
                .order_by(RefreshRow.id.desc())
                .limit(1)
            ).first()
        version = self._parts.registry.live(line.id)
        due = None
        if rules.is_automatic and open_ is None and version is not None:
            due = self._due(line.id, version)
        return RefreshWatch(
            line_id=line.id,
            rules=rules,
            current=None if open_ is None else self.get(open_.id),
            last=None if last is None else self.get(last.id),
            changed_since=None if seen is None else seen.changed_since,
            changed_count=0 if seen is None else seen.changed_count,
            looked_at=None if seen is None else seen.looked_at,
            due_at=None if due is None else due[0],
        )

    def current(self, line_id: str) -> Refresh | None:
        """The one that has not ended, without its log."""
        row = self._open(line_id)
        return None if row is None else _to_refresh(row, ())

    def get(self, refresh_id: str) -> Refresh:
        with self._read() as session:
            row = session.get(RefreshRow, refresh_id)
            if row is None:
                raise RefreshNotFoundError
            notes = session.scalars(
                select(RefreshNoteRow)
                .where(RefreshNoteRow.refresh_id == refresh_id)
                .order_by(RefreshNoteRow.id)
            ).all()
        return _to_refresh(row, notes)

    def list_of(self, line_id: str, *, limit: int = 20) -> list[Refresh]:
        """The newest first, without their logs."""
        with self._read() as session:
            query = select(RefreshRow).where(RefreshRow.line_id == line_id)
            rows = session.scalars(query.order_by(RefreshRow.id.desc()).limit(limit)).all()
        return [_to_refresh(row, ()) for row in rows]

    # The rules

    def rules(self, line_id: str) -> RefreshRules:
        with self._read() as session:
            row = session.get(RefreshLineRow, line_id)
        if row is None or row.settings is None:
            return RefreshRules()
        return _RULES.validate_python(row.settings)

    def _allowed_by(self, line_id: str) -> Actor | None:
        """Who let the candidates of this line go live without a question. Usually nobody."""
        with self._read() as session:
            row = session.get(RefreshLineRow, line_id)
        if row is None or row.allowed_by is None or not self.rules(line_id).goes_live_alone:
            return None
        return _ACTOR.validate_python(row.allowed_by)

    def set_rules(self, line_id: str, rules: RefreshRules, *, actor: Actor) -> None:
        """Whether a candidate goes live without a question has a call of its own."""
        _check(rules)
        line = self._parts.projects.require_writable(line_id)
        now = self.rules(line_id)
        kept = replace(
            rules,
            goes_live_alone=now.goes_live_alone,
            alone_reason=now.alone_reason,
            alone_allowed_by=now.alone_allowed_by,
        )
        self._store_rules(line, kept, actor, "monitoring.refresh_rules_changed")

    def let_go_live_alone(self, line_id: str, is_on: bool, *, reason: str, actor: Actor) -> None:
        """MON-5: only when a person turns it on for this model line, with a reason."""
        if not reason.strip():
            raise RefreshRulesNotValidError(
                "This needs a reason.",
                next_step="Write why nobody has to look at a candidate."
                if is_on
                else "Write why somebody has to look again.",
            )
        line = self._parts.projects.require_writable(line_id)
        kept = replace(
            self.rules(line_id),
            goes_live_alone=is_on,
            alone_reason=reason.strip() if is_on else None,
            alone_allowed_by=actor.name if is_on else None,
        )
        self._store_rules(
            line,
            kept,
            actor,
            "monitoring.refresh_goes_live_alone" if is_on else "monitoring.refresh_asks_again",
            allowed_by=actor if is_on else None,
            reason=reason,
        )

    def _store_rules(
        self,
        line: ModelLine,
        rules: RefreshRules,
        actor: Actor,
        action: str,
        *,
        allowed_by: Actor | None = None,
        reason: str | None = None,
    ) -> None:
        details = asdict(rules)
        if rules.alone_reason is not None:
            details["alone_reason"] = one_line(rules.alone_reason)
        if reason is not None:
            details["reason"] = one_line(reason)
        with self._lock, self._session() as session:
            row = _line_row(session, line)
            row.settings = _RULES.dump_python(rules, mode="json")
            if reason is not None:
                row.allowed_by = (
                    None if allowed_by is None else _ACTOR.dump_python(allowed_by, mode="json")
                )
            self._parts.audit.record(
                action,
                "model_line",
                line.id,
                details,
                category=AuditCategory.POLICY_CHANGE,
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
        # A line that waited for nothing may be due now.
        self._looked_at = None
        self.wake()

    # Small pieces

    def _choose(self, row: RefreshRow) -> Choice:
        version = self._parts.registry.get(row.from_version_id)
        return self._data.choose(
            version, seed=row.id, without=row.without, without_rows=row.without_rows
        )

    def _row(self, refresh_id: str) -> RefreshRow:
        with self._read() as session:
            row = session.get(RefreshRow, refresh_id)
        if row is None:
            raise RefreshNotFoundError
        return row

    def left_out(self, line_id: str) -> Collection[str]:
        """The documents that the open refresh does without."""
        row = self._open(line_id)
        return () if row is None else tuple(row.without)

    def _open(self, line_id: str) -> RefreshRow | None:
        query = select(RefreshRow).where(
            RefreshRow.line_id == line_id, RefreshRow.ended_at.is_(None)
        )
        with self._read() as session:
            return session.scalars(query).first()

    def _open_ids(self) -> list[str]:
        query = select(RefreshRow.id).where(RefreshRow.ended_at.is_(None)).order_by(RefreshRow.id)
        with self._read() as session:
            return list(session.scalars(query))

    def _keep(self, refresh_id: str, **values: object) -> None:
        """Before the next step, so that nothing is started twice."""
        with self._session() as session:
            row = session.get_one(RefreshRow, refresh_id)
            for name, value in values.items():
                setattr(row, name, value)

    def _note(self, session: Session, row: RefreshRow, step: RefreshStep, text: str) -> None:
        session.add(
            RefreshNoteRow(
                id=new_id(),
                refresh_id=row.id,
                line_id=row.line_id,
                at=self._now(),
                step=step,
                text=text,
            )
        )

    def _record(
        self,
        session: Session,
        action: str,
        row: RefreshRow,
        details: Mapping[str, str | int | bool | None],
        actor: Actor,
        result: AuditResult = AuditResult.SUCCEEDED,
    ) -> None:
        self._parts.audit.record(
            action,
            "refresh",
            row.id,
            {"line_id": row.line_id, **details},
            category=AuditCategory.JOB,
            result=result,
            project_id=row.project_id,
            actor=actor,
            session=session,
        )

    def _tell(self, row: RefreshRow) -> None:
        self._parts.publish(
            TOPIC_REFRESH,
            {"line_id": row.line_id, "refresh_id": row.id, "state": str(row.state)},
        )

    def _line_name(self, line_id: str) -> str:
        try:
            return self._parts.projects.get_line(line_id).name
        except Exception:  # only a name
            return line_id

    def _write_run_log(
        self, row: RefreshRow, summary: str, outcome: Outcome, reason: str | None
    ) -> None:
        started_by = _ACTOR.validate_python(row.started_by)
        trigger = {
            RefreshTrigger.DOCUMENTS: Trigger(
                kind=TriggerKind.DOCUMENT_CHANGE, name="Changed documents"
            ),
            RefreshTrigger.TEST: Trigger(kind=TriggerKind.SCHEDULE, name="A failed test"),
        }.get(RefreshTrigger(row.trigger), Trigger(kind=TriggerKind.USER, name=started_by.name))
        event = LineEvent(
            stage=Stage.MONITOR,
            summary=summary,
            trigger=trigger,
            outcome=outcome,
            run_id=row.id,
            result_path=_page(row.line_id),
            reason=reason,
        )
        try:
            self._parts.projects.log(row.line_id, event)
        except Exception:  # the refresh itself is stored
            _log.exception("The run log of the line %s was not written", row.line_id)


_RUNS = "A refresh of this model line runs already."
_LOOK_AT_IT = "Look at how far it is, or stop it."


def _cannot_take_over(name: str, why: str | None, next_step: str | None) -> End:
    return End(
        state=RefreshState.CANDIDATE,
        reason=f"{name} may answer real users, and it could not take over. {why or ''}".strip(),
        next_step=next_step or "Open “Serving”, and look at why it did not start.",
        path="/serving",
    )


def _page(line_id: str) -> str:
    return f"/monitoring/lines/{line_id}/refresh"


def _have(count: int) -> str:
    return _verb(count, "has", "have")


def _verb(count: int, one: str, more: str) -> str:
    return one if count == 1 else more


def _all_hold(choice: Choice) -> str:
    if not choice.documents:
        return f"Nothing that {choice.version.name} has learnt from has changed."
    count = len(choice.documents)
    return (
        f"{amount(count, 'document')} changed, and every passage behind the rows still says the "
        "same. There is nothing new to learn."
    )


def _no_plan(
    line_id: str, problem: str, next_step: str, version: Version | None = None
) -> RefreshPlan:
    return RefreshPlan(
        line_id=line_id,
        version_id=None if version is None else version.id,
        version_name=None if version is None else version.name,
        documents=(),
        documents_total=0,
        rows_total=0,
        rows_of_changed=0,
        rows_out=0,
        rows_new=0,
        rows_kept=0,
        passages_new=0,
        documents_uncut=0,
        goes_on=False,
        start_reason="",
        problem=problem,
        next_step=next_step,
    )


def _missing(rows: Iterable[tuple[str, NewRow]], there: Collection[str]) -> Iterable[NewRow]:
    """After a stop in the middle, a part of them is in the draft already."""
    return (row for digest, row in rows if digest not in there)


def _needs(method: Method) -> RowKind:
    return RowKind.PREFERENCE if method.compares else RowKind.CHAT


def _why_worse(run: EvaluationRun, rules: Sequence[RuleResult]) -> str | None:
    failed = _words(rules)
    live = run.against_live
    if live is None or live.comparison is None:
        return failed
    if live.comparison.difference is not Difference.WORSE:
        return failed
    return " ".join(it for it in (live.comparison.detail, failed) if it)


def _words(rules: Sequence[RuleResult]) -> str | None:
    failed = [it for it in rules if it.status is RuleStatus.FAILED]
    said = [f"{it.title}: {it.detail}" for it in failed[:MOST_RULES_SHOWN]]
    if len(failed) > MOST_RULES_SHOWN:
        said.append(f"{len(failed) - MOST_RULES_SHOWN:,} more rules failed.")
    return " ".join(said) or None


def _check(rules: RefreshRules) -> None:
    for value, low, high, name in (
        (rules.wait_hours, 0, 24 * 30, "The waiting time in hours"),
        (rules.days_between, 0, 365, "The days between two refreshes"),
        (rules.keep_percent, 1, 100, "The share of the earlier rows"),
    ):
        if not low <= value <= high:
            raise RefreshRulesNotValidError(
                f"{name} is {value:,}, and it has to be from {low} to {high:,}.",
                next_step="Choose a number in this range.",
            )


def _line_row(session: Session, line: ModelLine) -> RefreshLineRow:
    row = session.get(RefreshLineRow, line.id)
    if row is None:
        row = RefreshLineRow(
            line_id=line.id,
            project_id=line.project_id,
            settings=None,
            allowed_by=None,
            handled={},
            handled_check=None,
            changed_since=None,
            changed_count=0,
            looked_at=None,
        )
        session.add(row)
    return row


def _to_refresh(row: RefreshRow, notes: Sequence[RefreshNoteRow]) -> Refresh:
    actor = _ACTOR.validate_python(row.started_by)
    return Refresh(
        id=row.id,
        line_id=row.line_id,
        project_id=row.project_id,
        trigger=RefreshTrigger(row.trigger),
        trigger_detail=row.trigger_detail,
        started_by=actor.name if actor.kind is ActorKind.USER else "The app",
        from_version_id=row.from_version_id,
        from_version_name=row.from_version_name,
        goes_on=row.goes_on,
        state=RefreshState(row.state),
        step=RefreshStep(row.step),
        reason=row.reason,
        next_step=row.next_step,
        screen_path=row.screen_path,
        can_go_on=row.can_go_on and not row.may_go_on,
        tries=row.tries,
        next_at=row.next_at,
        dataset_version_id=row.dataset_version_id,
        run_id=row.run_id,
        version_id=row.version_id,
        evaluation_run_id=row.evaluation_run_id,
        started_at=row.started_at,
        ended_at=row.ended_at,
        notes=tuple(RefreshNote(at=it.at, step=RefreshStep(it.step), text=it.text) for it in notes),
    )
