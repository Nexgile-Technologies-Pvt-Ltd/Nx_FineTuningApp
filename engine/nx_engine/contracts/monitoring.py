"""What the `monitoring` module offers the other modules.

It tests every version that answers real users at set times, and compares the result with the
one at release (MON-1, MON-2)::

    registry.get(Monitoring).watch(line_id)        the next check, the last one, open alerts
    registry.get(Monitoring).alerts(line_id=...)   what needs attention
    registry.get(Monitoring).check_now(line_id)    after you changed something about a live version

"The model got worse" and "the check did not run" are two kinds of alert. **Do not read "no
alert" as "all is well".** Ask ``LineWatch.state``: it is ``FINE`` only after a check that ran,
in time.

It also looks at the live traffic (MON-3), because users may ask something else today than what
the tests ask::

    registry.get(Monitoring).traffic(line_id)      did the questions change, or the answers?
    registry.get(Monitoring).points(line_id, TrafficKind.INPUTS)      day by day

A change in what people ask and a change in how good the answers are stay apart: they have
their own points and their own alerts.

When a live version clearly fails, it steps back by itself (MON-6)::

    registry.get(Monitoring).step_back(line_id)    does it fail, what was done, who has to look

First the version that was live before answers again, then the next model of the routing policy.
There is no way forward without a person.

When documents change, or when a live version fails its test, a refresh trains a new candidate
from what changed and a sample of the earlier rows (MON-4, MON-5, MON-8)::

    registry.get(Monitoring).plan_refresh(line_id)     what changed, and what a refresh would do
    registry.get(Monitoring).start_refresh(line_id)    do it, up to the question for the release

Rates are fractions from 0 to 1. Times are UTC.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.contracts.pricing import Money
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError

TOPIC_ALERT = "monitoring.alert"
"""Data: `alert_id`, `kind`, `line_id`, `state`. For a new alert, a new finding, and its end."""
TOPIC_CHECK = "monitoring.check"
"""Data: `check_id`, `line_id`, `version_id`, `state`. Each time a check changes its state."""
TOPIC_TRAFFIC = "monitoring.traffic"
"""Data: `line_id`. The comparison of the live traffic has a new point, or other settings."""
TOPIC_STEP_BACK = "monitoring.step_back"
"""Data: `line_id`, `step_back_id`, `state`. The app steps back from a live version, or a person
has looked."""

TOPIC_REFRESH = "monitoring.refresh"
"""Data: `line_id`, `refresh_id`, `state`. Each time a refresh gets further, waits or ends."""

TOPIC_TEST_CASES = "monitoring.test_cases"
"""Data: `line_id`. Suggestions for its test cases came, went or were decided."""

TOPIC_REMOVAL = "monitoring.removal"
"""Data: `project_id`, `removal_id`, `state`. Each time a removal gets further, waits or ends."""

DEFAULT_LIMIT = 50


# When


class CheckEvery(StrEnum):
    HOUR = "hour"
    SIX_HOURS = "six_hours"
    DAY = "day"
    WEEK = "week"


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchSchedule:
    """When a model line is checked. A line gets one by itself when a version goes live."""

    every: CheckEvery = CheckEvery.DAY
    at: str = "02:00"
    """For a day and a week: hours and minutes, by the clock of this computer."""
    weekday: int = 0
    """For a week. 0 is Monday."""
    test_set_id: str | None = None
    """None means the test set that the release was decided with."""
    time_limit_minutes: int = 240
    """A check that takes longer is stopped, and counts as "did not run" (proposed)."""
    is_on: bool = True
    off_reason: str | None = None
    """Why somebody turned the checks off. The screens show it until they are on again."""


# Checks


class CheckState(StrEnum):
    WAITING = "waiting"
    """It is due, and another check runs first."""
    RUNNING = "running"
    FINE = "fine"
    WORSE = "worse"
    """Below a limit of the policy, or clearly worse than at release."""
    NOT_RUN = "not_run"
    """It did not start, stopped, took too long, or has too many errors to say anything."""
    SKIPPED = "skipped"
    """The version did not answer real users any more when its turn came."""

    @property
    def has_ended(self) -> bool:
        return self not in (CheckState.WAITING, CheckState.RUNNING)


class StartKind(StrEnum):
    """Where the result comes from that a check is compared with."""

    RELEASE = "release"
    FIRST_CHECK = "first_check"
    """The test at release has no result that can be used."""
    NEW_TEST_SET = "new_test_set"
    """The test set changed, so the old result says nothing about the new cases."""


class Trend(StrEnum):
    BETTER = "better"
    WORSE = "worse"
    NO_CLEAR_CHANGE = "no_clear_change"
    """The change is inside the uncertainty. This is no alert."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PartResult:
    """All cases, or one part of the test set, against the starting value."""

    name: str | None
    """None stands for all cases."""
    cases: int
    passed: int
    errors: int
    rate: float
    low: float | None
    high: float | None
    start_rate: float | None = None
    change: float | None = None
    change_low: float | None = None
    change_high: float | None = None
    trend: Trend | None = None
    """None when there is nothing to compare with."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckFinding:
    """One thing that is wrong, for example a part of the test set that fell."""

    key: str
    """The same problem has the same key in the next check."""
    title: str
    detail: str
    slice: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveCheck:
    """One test of one live version."""

    id: str
    line_id: str
    version_id: str
    version_name: str
    state: CheckState
    by_hand: bool
    due_at: datetime
    is_late: bool
    """The computer was off or busy at the time. It ran as soon as it could."""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    run_id: str | None = None
    """The test run in ``evaluation``."""
    test_set_id: str | None = None
    test_set_version: int | None = None
    parts: tuple[PartResult, ...] = ()
    """All cases first."""
    findings: tuple[CheckFinding, ...] = ()
    reason: str | None = None
    """Why it did not run."""
    next_step: str | None = None
    start_kind: StartKind | None = None
    is_start: bool = False
    """Its result is the new starting value. There was nothing to compare it with."""
    notes: tuple[str, ...] = ()


# Alerts


class AlertKind(StrEnum):
    WORSE = "worse"
    NOT_RUN = "not_run"
    MAY_NOT_SERVE = "may_not_serve"
    """The version answers real users, and it may not, or soon may not any more."""
    BROKEN_LINKS = "broken_links"
    """The trace from versions to documents has holes."""
    INPUTS_CHANGED = "inputs_changed"
    """Users ask something else than before. This alone does not say that the answers got worse."""
    INPUTS_NOT_READ = "inputs_not_read"
    """The requests could not be read, so nobody knows whether they changed."""
    QUALITY_FELL = "quality_fell"
    """Fewer answers to real users are as good as those of the reference."""
    QUALITY_NOT_SCORED = "quality_not_scored"
    """The sample of live answers could not be scored, for example because its budget is used up."""
    STEPPED_BACK = "stepped_back"
    """A live version clearly failed, and the app stepped back from it, or could not."""
    FAILURES_NOT_SEEN = "failures_not_seen"
    """Nobody can see whether the live versions fail, so the app would not step back."""
    REFRESH_FAILED = "refresh_failed"
    """A refresh failed three times, or its candidate is worse than the live version."""
    REMOVAL_WAITS = "removal_waits"
    """The removal of a document or a person cannot go on without somebody, or the end date of a
    risk that somebody accepted has passed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchAlert:
    """One problem. When it comes up again, ``count`` goes up and no new alert is made."""

    id: str
    kind: AlertKind
    title: str
    detail: str
    next_step: str
    findings: tuple[CheckFinding, ...]
    line_id: str | None
    """None for an alert about the whole workspace."""
    version_id: str | None
    check_id: str | None
    """The newest check that found it."""
    count: int
    first_at: datetime
    last_at: datetime
    is_open: bool
    closed_at: datetime | None = None
    closed_by: str | None = None
    close_reason: str | None = None
    removal_id: str | None = None


# Live traffic


class TrafficKind(StrEnum):
    INPUTS = "inputs"
    """What people ask. Read from the log of the router, which costs nothing."""
    QUALITY = "quality"
    """How good the answers are. A judge compares a sample of them with the reference."""


class InputKind(StrEnum):
    """What a change in the inputs is looked for in."""

    TASK = "task"
    AGENT = "agent"
    LENGTH = "length"
    WORDS = "words"
    """The words of the questions. Only from requests that may be stored."""


class PointState(StrEnum):
    STARTING = "starting"
    """The start is being measured, and later days are compared with it."""
    NO_CLEAR_CHANGE = "no_clear_change"
    CHANGED = "changed"
    """For the inputs: they changed. For the quality: it is clearly worse."""
    BETTER = "better"
    EXPECTED = "expected"
    """The inputs changed, and somebody said that this is expected."""
    NOT_ENOUGH_DATA = "not_enough_data"
    """Even 28 days together have too few requests."""
    NOT_RUN = "not_run"
    """The answers could not be scored. ``reason`` says why."""


@dataclass(frozen=True, slots=True, kw_only=True)
class InputMove:
    """One thing that people ask more or less often than at the start."""

    kind: InputKind
    value: str
    """A task, an agent, a class of lengths or a word. Empty when the request named none."""
    label: str
    """The same for the screen."""
    share: float
    start_share: float
    is_expected: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class TrafficPoint:
    """What the days up to ``until`` show, all together."""

    kind: TrafficKind
    since: datetime
    until: datetime
    """Not included. Days are days in UTC."""
    size: int
    """The sample size: requests for the inputs, scored answers for the quality."""
    state: PointState
    reason: str
    """One sentence."""
    version_id: str | None = None
    """Only for the quality."""
    version_name: str | None = None
    moves: tuple[InputMove, ...] = ()
    """Only for the inputs, the largest first."""
    questions: int = 0
    """Only for the inputs: how many questions the words come from."""
    good: int = 0
    """Only for the quality: answers that are as good as those of the reference."""
    rate: float | None = None
    low: float | None = None
    high: float | None = None
    start_rate: float | None = None
    not_scored: int = 0
    """Drawn answers without a score. They count neither for nor against the version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TrafficStart:
    """What later days are compared with."""

    kind: TrafficKind
    since: datetime
    until: datetime | None
    """None while it is being measured."""
    size: int
    reason: str
    """Why the comparison began here."""
    version_name: str | None = None
    rate: float | None = None
    reference_name: str | None = None
    judge_name: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpectedChange:
    """A campaign or a season. Such a change makes no alert until the day it ends."""

    id: str
    kinds: tuple[InputKind, ...]
    reason: str
    until: datetime
    set_at: datetime
    set_by: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveSampleSettings:
    """Which live answers are scored. Off until somebody turns it on, because it costs money and
    because a hosted reference or judge gets the questions."""

    is_on: bool = False
    rate: float = 0.05
    """The share of the requests that is drawn (proposed)."""
    task_rates: Mapping[str, float] = field(default_factory=dict)
    """Another share for single tasks."""
    most_a_day: int = 40
    """For the whole model line (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TrafficWatch:
    """What the live traffic of a model line says now."""

    line_id: str
    line_name: str
    project_id: str
    inputs: TrafficPoint | None
    """The newest point. None before the first whole day."""
    inputs_start: TrafficStart | None
    words_problem: str | None
    """Why the words of the questions are not compared."""
    quality: tuple[TrafficPoint, ...]
    """The newest point of each version that answers real users."""
    quality_start: TrafficStart | None
    sample: LiveSampleSettings
    scoring_problem: str | None
    """Why no answer can be scored now."""
    scoring_next_step: str | None
    waiting: int
    """Drawn answers that wait for their score."""
    budget: Money | None
    """For a month. None when nobody set one, and then nothing is scored."""
    spent: Money | None
    """In this month."""
    expected: tuple[ExpectedChange, ...]
    """Those that hold now."""


# The way back


class FailureRule(StrEnum):
    """What shows that a live version clearly fails."""

    ERRORS = "errors"
    """Too many requests got no answer from it."""
    LATENCY = "latency"
    """Its answers take too long."""
    QUALITY = "quality"
    """Its answers got clearly worse."""
    NOT_RUNNING = "not_running"
    """No model server runs it any more."""


class FailureCause(StrEnum):
    """Where the failure comes from, as far as the app can see it."""

    VERSION = "version"
    """The answers themselves are bad."""
    SERVER = "server"
    """Its model server stopped or cannot be reached, for example because the GPU is full."""
    COMPUTER = "computer"
    """Versions of other model lines fail at the same time, so it is the computer, its GPU or
    its network."""
    LOAD = "load"
    """More requests come at once than it can answer."""
    NOT_KNOWN = "not_known"


@dataclass(frozen=True, slots=True, kw_only=True)
class StepBackRules:
    """When the app steps back from a live version by itself. The numbers are proposed."""

    is_on: bool = True
    """When it is off, the app only gives an alert."""
    off_reason: str | None = None
    """Why somebody turned it off. The screens show it until it is on again."""
    minutes: int = 10
    """The app looks at so many minutes. A version that always fails is left within this time."""
    fewest_requests: int = 20
    """With fewer in this time the app says "too few", and does nothing."""
    most_errors: float = 0.25
    """The share of failed requests that has to be clearly passed."""
    slowest_seconds: float | None = None
    """95 of 100 answers have to be faster. None: the time is not looked at."""
    quality_drop: float | None = 0.1
    """So much smaller the share of good answers has to be, since the start. None: not looked at."""


class HealthState(StrEnum):
    WORKS = "works"
    FAILS = "fails"
    NOT_CLEAR = "not_clear"
    """Above a limit, and it may be chance, or over already."""
    TOO_FEW = "too_few"
    """Too few requests to say anything. This is not "it works"."""
    HELD_BACK = "held_back"
    """It gets no requests, until a person lets it answer again."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveHealth:
    """How one version has answered real users in the last minutes."""

    version_id: str
    version_name: str
    state: HealthState
    reason: str
    """One sentence."""
    since: datetime
    requests: int
    failed: int
    p95_seconds: float | None = None
    """95 of 100 answers were faster."""


class StepBackTo(StrEnum):
    LAST_GOOD_VERSION = "last_good_version"
    """The version that was live before, and may still answer real users."""
    BEFORE_THE_MOVE = "before_the_move"
    """A new version had a part of the traffic. What had it before gets all of it again."""
    NEXT_MODEL = "next_model"
    """The version is held back, so the router takes the next model of its policy."""
    NOTHING = "nothing"
    """Nothing else can answer, so the app only gives an alert."""


class BackStepState(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class BackStep:
    """One step from what fails to what answers instead."""

    id: str
    version_id: str
    """What failed. For the next model of the policy, this is its ID in the router."""
    version_name: str
    rule: FailureRule
    reason: str
    """What was seen, with the numbers."""
    cause: FailureCause
    cause_detail: str
    to: StepBackTo
    to_name: str
    """What answers instead: a version, or the models of the policy. Empty for "nothing"."""
    to_version_id: str | None
    passed_over: str | None
    """Why a better way back was not possible."""
    state: BackStepState
    problem: str | None
    """Why the step failed."""
    started_at: datetime
    ended_at: datetime | None = None


class StepBackState(StrEnum):
    MOVING = "moving"
    STEPPED_BACK = "stepped_back"
    """Something else answers. It stays so until a person has looked."""
    ALERT_ONLY = "alert_only"
    """It fails, and nothing else can answer."""
    CLOSED = "closed"


@dataclass(frozen=True, slots=True, kw_only=True)
class StepBack:
    """All steps from the first failure to the moment at which a person looked at it. While it is
    open, the app only steps further back."""

    id: str
    line_id: str
    state: StepBackState
    summary: str
    """What happened, in one sentence."""
    steps: tuple[BackStep, ...]
    """The first one first."""
    opened_at: datetime
    closed_at: datetime | None = None
    closed_by: str | None = None
    close_reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StepBackWatch:
    """What the app sees of the live versions of a line, and what it did."""

    line_id: str
    line_name: str
    rules: StepBackRules
    looked_at: datetime | None
    """None before the first look."""
    problem: str | None
    """Why nobody can see whether they fail."""
    next_step: str | None
    versions: tuple[LiveHealth, ...]
    open: StepBack | None
    """The one that a person has to look at."""
    earlier: tuple[StepBack, ...]
    """The closed ones, the newest first."""


# One line


class WatchState(StrEnum):
    """The most urgent thing about a line. Only ``FINE`` is good news."""

    NO_LIVE_VERSION = "no_live_version"
    OFF = "off"
    """Somebody turned the checks off."""
    NEEDS_ATTENTION = "needs_attention"
    OVERDUE = "overdue"
    """A check should have started by now, and has not."""
    NOT_CHECKED_YET = "not_checked_yet"
    FINE = "fine"


@dataclass(frozen=True, slots=True, kw_only=True)
class LineWatch:
    line_id: str
    line_name: str
    project_id: str
    state: WatchState
    reason: str
    """Why it is in this state, in one sentence."""
    schedule: WatchSchedule
    next_check_at: datetime | None
    """None only when the checks are off, or when no version is live."""
    live_versions: tuple[str, ...]
    """The names of the versions that answer real users now."""
    running: LiveCheck | None
    last: LiveCheck | None
    """The newest check that has ended."""
    alerts: tuple[WatchAlert, ...]
    """The open ones."""


# A refresh


class RefreshTrigger(StrEnum):
    PERSON = "person"
    DOCUMENTS = "documents"
    """Documents behind the live version changed."""
    TEST = "test"
    """The live version did worse in a test at a set time."""


class RefreshStep(StrEnum):
    """In this order. A step that has nothing to do is left out."""

    APPROVAL = "approval"
    """Only when nobody started it by hand: a person allows the cost."""
    PASSAGES = "passages"
    TEST_CASES = "test_cases"
    """Test cases that rest on changed passages need a decision, before anything costs money."""
    PAIRS = "pairs"
    DATASET = "dataset"
    TRAINING = "training"
    TEST = "test"
    RELEASE = "release"


class RefreshState(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"
    """For a person, a budget, or the next try. ``Refresh.reason`` says for what."""
    CANDIDATE = "candidate"
    """It has ended well: the candidate waits for a decision about its release."""
    LIVE = "live"
    """It has ended well, and the candidate went live by a rule of the model line."""
    NOT_NEEDED = "not_needed"
    """There was nothing new to learn."""
    WORSE = "worse"
    """The candidate did not pass its test. The live version stays."""
    FAILED = "failed"
    """Three tries did not help."""
    CANCELLED = "cancelled"

    @property
    def has_ended(self) -> bool:
        return self not in (RefreshState.RUNNING, RefreshState.WAITING)


class DocumentEffect(StrEnum):
    CHANGED = "changed"
    GONE = "gone"
    """Deleted at the source, or taken out by a person or a rule."""
    NOT_READABLE = "not_readable"
    """There is a newer version, and it cannot be used yet."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangedDocument:
    id: str
    name: str
    effect: DocumentEffect
    detail: str
    rows: int
    """The rows that cite it. Not all of them have to be affected."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RefreshRules:
    is_automatic: bool = False
    """Start by itself when documents change, or when the live version fails a test."""
    wait_hours: int = 24
    """After the first change, so that the changes of a day come into one refresh (proposed)."""
    days_between: int = 7
    """At least so many days from one automatic refresh to the next (proposed)."""
    keep_percent: int = 20
    """This share of the earlier rows is trained again, so that the model does not forget
    (proposed)."""
    goes_live_alone: bool = False
    """A candidate that passes everything goes live and nobody is asked. Off unless a person
    turned it on for this model line, with a reason."""
    alone_reason: str | None = None
    alone_allowed_by: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RefreshPlan:
    """What a refresh would do now. Looking at it changes nothing."""

    line_id: str
    version_id: str | None
    """The live version that it would go on from."""
    version_name: str | None
    documents: tuple[ChangedDocument, ...]
    documents_total: int
    """Behind the live version, changed or not."""
    rows_total: int
    rows_of_changed: int
    """Rows that cite a changed document. Most of them can still hold."""
    rows_out: int
    """These do not hold any more."""
    rows_new: int
    """Rows in newer frozen dataset versions that the live version has not learnt from."""
    rows_kept: int
    """The sample of earlier rows. All that still hold for a start from the base model."""
    passages_new: int
    """Passages in changed documents that nobody has written a row for."""
    documents_uncut: int
    """Changed documents whose new version was not cut into passages yet."""
    goes_on: bool
    """True: the training goes on from the live version. False: it starts from the base model,
    with all rows that still hold."""
    start_reason: str
    """Why it goes on, or why it starts from the base model."""
    problem: str | None = None
    """Why it cannot start."""
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RefreshNote:
    """One line of the log of a refresh."""

    at: datetime
    step: RefreshStep
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Refresh:
    id: str
    line_id: str
    project_id: str
    trigger: RefreshTrigger
    trigger_detail: str
    """Which documents or which test, or the reason of the person. That can be empty."""
    started_by: str
    from_version_id: str
    from_version_name: str
    goes_on: bool | None
    """True: the training went on from the live version. False: it began with the base model.
    None: that is not decided yet."""
    state: RefreshState
    step: RefreshStep
    reason: str | None
    """What it waits for, or how it ended."""
    next_step: str | None
    screen_path: str | None
    """Where a person does what it waits for."""
    can_go_on: bool
    """A person can say that their part is done, or that it goes on without it."""
    tries: int
    next_at: datetime | None
    dataset_version_id: str | None
    run_id: str | None
    version_id: str | None
    """The candidate."""
    evaluation_run_id: str | None
    started_at: datetime
    ended_at: datetime | None
    notes: tuple[RefreshNote, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RefreshWatch:
    line_id: str
    rules: RefreshRules
    current: Refresh | None
    """The one that runs or waits. A model line has at most one."""
    last: Refresh | None
    """The newest one that has ended."""
    changed_since: datetime | None
    """When the app first saw a change after the last refresh, in a document behind the live
    version."""
    changed_count: int
    looked_at: datetime | None
    """When the app last compared the documents with the live version. None before the first
    time."""
    due_at: datetime | None
    """When the next one starts by itself. A person still has to allow it, unless the gate is
    off. None when none is planned."""


# Test cases that rest on documents (MON-7)


class SuggestionKind(StrEnum):
    CHANGE = "change"
    """The rule behind the case changed."""
    REMOVE = "remove"
    """The rule behind the case is gone."""
    ADD = "add"
    """A rule is new, and no case asks for it."""


class SuggestionRank(StrEnum):
    """The most urgent one first."""

    ANSWER = "answer"
    """The question or the answer names something that the new text says in another way."""
    CHECK = "check"
    """Something changed in a sentence behind the answer, or a new rule has no case."""
    WORDING = "wording"
    """Only the words changed, as far as the app can see. Nothing waits for these."""


class SuggestionState(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    """Decided, and not in the test set yet."""
    DECLINED = "declined"
    """A person looked, and the test set stays as it is here."""
    APPLIED = "applied"
    GONE = "gone"
    """The document or the case changed again before anybody decided."""


class CaseDecision(StrEnum):
    TAKE = "take"
    """The case gets this question and answer. For a new rule: this case comes in."""
    REMOVE = "remove"
    """The case leaves the test set. Earlier versions keep it."""
    DECLINE = "decline"
    """The case stays as it is. For a new rule: it needs no case."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PassagePair:
    """A passage behind a case, as it was and as it is."""

    document_id: str
    document_name: str
    old_text: str | None
    """None for a new rule."""
    new_text: str | None
    """None when nothing took its place."""
    page: int | None = None
    """Of the new passage."""
    old_sentences: tuple[str, ...] = ()
    """What changed in the old text, word for word."""
    new_sentences: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseDraft:
    """A question and an answer that nobody has decided about yet."""

    question: str
    reference: str
    suggested_by: str | None
    """The name of the model. None when no model wrote it."""
    detail: str = ""
    """What to look at, such as a number that is not in the passage."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseSuggestion:
    id: str
    line_id: str
    test_set_id: str
    test_set_name: str
    case_key: str | None
    """None for a new rule."""
    kind: SuggestionKind
    rank: SuggestionRank
    why: tuple[str, ...]
    question: str | None
    """Of the case as it is. None for a new rule."""
    reference: str | None
    slice: str | None
    is_critical: bool
    passages: tuple[PassagePair, ...]
    """All passages of this case that changed, also from several documents."""
    draft: CaseDraft | None
    writing_with: str | None
    """The model that is writing a draft now, or waits to."""
    draft_problem: str | None
    """Why the model wrote none."""
    state: SuggestionState
    found_at: datetime
    decision: CaseDecision | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    new_question: str | None = None
    """As the person decided it."""
    new_reference: str | None = None
    test_set_version: int | None = None
    """The version that has the change."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseWatch:
    """What changed documents mean for the test cases of a model line."""

    line_id: str
    looked_at: datetime | None
    """None before the first look."""
    problem: str | None
    """Why the last look did not work."""
    to_decide: int
    """Without those where only the wording changed, and without new rules."""
    only_wording: int
    new_rules: int
    to_apply: int
    """Decided, and not in the test set yet."""
    blind_cases: int
    """So many blind cases rest on a passage that changed. Nobody learns which ones here."""
    not_compared: tuple[str, ...]
    """Changed documents whose new text was not read or not cut yet. Nobody knows what they mean
    for a case."""


# Errors


class LineNotWatchedError(NotFoundError):
    code = "monitoring.line_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such model line.", next_step="Open the list, and choose a model line."
        )


class NothingToCheckError(ConflictError):
    code = "monitoring.nothing_to_check"

    def __init__(self) -> None:
        super().__init__(
            "No version of this model line answers real users, so there is nothing to check.",
            next_step="Release a version, and give it traffic.",
        )


class CheckNotFoundError(NotFoundError):
    code = "monitoring.check_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such check.", next_step="Open the model line, and choose a check."
        )


class AlertNotFoundError(NotFoundError):
    code = "monitoring.alert_not_found"

    def __init__(self) -> None:
        super().__init__("There is no such alert.", next_step="Load the list of alerts again.")


class ScheduleNotValidError(InvalidError):
    code = "monitoring.schedule_not_valid"


class LiveSampleNotValidError(InvalidError):
    code = "monitoring.live_sample_not_valid"


class StepBackRulesNotValidError(InvalidError):
    code = "monitoring.step_back_rules_not_valid"


class StepBackNotFoundError(NotFoundError):
    code = "monitoring.step_back_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such step back.", next_step="Open the model line, and look at its list."
        )


class RefreshRulesNotValidError(InvalidError):
    code = "monitoring.refresh_rules_not_valid"


class RefreshNotPossibleError(ConflictError):
    """There is nothing to refresh, or something is in the way."""

    code = "monitoring.refresh_not_possible"


class RefreshNotFoundError(NotFoundError):
    code = "monitoring.refresh_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such refresh.", next_step="Open the model line, and look at its list."
        )


class SuggestionNotFoundError(NotFoundError):
    code = "monitoring.suggestion_not_found"

    def __init__(self) -> None:
        super().__init__(
            "There is no such suggestion.", next_step="Load the list of suggestions again."
        )


class SuggestionStateError(ConflictError):
    """Somebody decided already, or the document changed again."""

    code = "monitoring.suggestion_not_open"


class DecisionNotValidError(InvalidError):
    code = "monitoring.case_decision_not_valid"


# The calls


@runtime_checkable
class Monitoring(Protocol):
    def watch(self, line_id: str) -> LineWatch:
        """How a model line is doing. Raises LineNotWatchedError."""
        ...

    def alerts(
        self,
        *,
        line_id: str | None = None,
        only_open: bool = True,
        limit: int = DEFAULT_LIMIT,
    ) -> Sequence[WatchAlert]:
        """The newest first. Without ``line_id``, those of the whole workspace."""
        ...

    def checks(self, line_id: str, *, limit: int = DEFAULT_LIMIT) -> Sequence[LiveCheck]:
        """The newest first."""
        ...

    def check_now(self, line_id: str) -> Sequence[LiveCheck]:
        """Test each version of the line that answers real users, as soon as no other check
        runs. A version whose check already waits or runs gets no second one. Raises
        NothingToCheckError and LineNotWatchedError."""
        ...

    def traffic(self, line_id: str) -> TrafficWatch:
        """What the live traffic says now. Raises LineNotWatchedError."""
        ...

    def points(
        self,
        line_id: str,
        kind: TrafficKind,
        *,
        version_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Sequence[TrafficPoint]:
        """One for each day, the newest first."""
        ...

    def step_back(self, line_id: str) -> StepBackWatch:
        """Whether the live versions clearly fail, and what the app did about it. Raises
        LineNotWatchedError."""
        ...

    def test_cases(self, line_id: str) -> CaseWatch:
        """How many test cases rest on documents that changed since. Raises
        LineNotWatchedError."""
        ...

    def refresh(self, line_id: str) -> RefreshWatch:
        """The rules, and the refresh that runs or ran last. Raises LineNotWatchedError."""
        ...

    def plan_refresh(
        self,
        line_id: str,
        *,
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
    ) -> RefreshPlan:
        """What changed since the live version was trained, and what ``start_refresh`` would do
        about it. It reads every row of its datasets, so ask for it only when somebody looks.
        Raises LineNotWatchedError."""
        ...

    def start_refresh(
        self,
        line_id: str,
        *,
        reason: str = "",
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
    ) -> Refresh:
        """Train a new candidate for whoever is acting now. With ``from_the_start`` it begins with
        the base model, because a model that goes on does not forget. No row that cites one of
        ``without_documents`` is used. Raises RefreshNotPossibleError and LineNotWatchedError."""
        ...
