"""One run with the concept map against one without it, for a model line (CUR-13).

Both sides begin with the dataset that was counted and get new pairs from the same number of passages. Only the way
in which the passages are chosen is different: by the thin terms of the map, or spread over all
documents. Then both are trained with the choices of an earlier run, and answer the same test set.

`tick` takes each comparison as far as it gets now. What a step has started is stored at once, so a restart
goes on at the same place and starts nothing twice.
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from enum import StrEnum
from itertools import batched
from typing import Any

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ConceptMap
from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    NewRow,
    RowKind,
    Split,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.evaluation import (
    Difference,
    Evaluation,
    EvaluationRun,
    PairedComparison,
    RunComparison,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import GateOpenError, Registry
from nx_engine.contracts.security import THE_APP, Actor, Security, UnderHoldError
from nx_engine.contracts.training import DatasetRef, Run, RunRecord, RunSpec, RunState, Training
from nx_engine.core import db, jobs, registry
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .by_hand.replay import own_text
from .chunks import Chunks
from .concept_map import ConceptMaps
from .coverage import Lines, MapGap, TermsIn, actor, log, open_line, test_cases
from .map_runs import chunk_ids_of, spread
from .models import ChunkRow, MapCaseRow, MapLineRow, MapTrialRow

_log = logging.getLogger(__name__)
_ACTOR = TypeAdapter(Actor)

PASSAGES = 50
MOST_PASSAGES = 5000
"""(proposed) Passages that each side gets new pairs from."""
REGISTERED_WITHIN = timedelta(minutes=10)
UNEVEN = 0.1
"""(proposed) With a larger difference in new pairs, the result has a warning."""


class MapSide(StrEnum):
    WITH = "with_map"
    WITHOUT = "without_map"


NAMES: Mapping[MapSide, str] = {
    MapSide.WITH: "with the concept map",
    MapSide.WITHOUT: "without the concept map",
}


class MapTrialStep(StrEnum):
    PASSAGES = "passages"
    PAIRS = "pairs"
    DATASETS = "datasets"
    TRAINING = "training"
    TESTS = "tests"


STEPS = tuple(MapTrialStep)


class MapTrialState(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"
    """A person has to do something first."""
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


OPEN = (MapTrialState.RUNNING, MapTrialState.WAITING)


class MapVerdict(StrEnum):
    HELPS = "helps"
    MIXED = "mixed"
    """It helps in one place and harms in another, so a person decides."""
    NOT_CLEAR = "not_clear"
    HARMS = "harms"


class MapDecision(StrEnum):
    ON = "on"
    OFF = "off"


SAID: Mapping[MapVerdict, str] = {
    MapVerdict.HELPS: "The run with the map is better than the one without it, by more than chance.",
    MapVerdict.MIXED: "The map helps in one place and harms in another. Somebody has to decide.",
    MapVerdict.NOT_CLEAR: "The difference is not clear, so the map stays off.",
    MapVerdict.HARMS: "The run with the map is worse, so the map stays off.",
}


@dataclass(frozen=True, slots=True)
class Plan:
    """What a comparison would do, and what is missing for it."""

    line_id: str
    run: Run | None
    version: DatasetVersion | None
    test_set: TestSet | None
    thin_terms: int
    problem: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True)
class Go:
    """On to the next step."""


@dataclass(frozen=True, slots=True)
class Busy:
    says: str


@dataclass(frozen=True, slots=True)
class Wait:
    reason: str
    next_step: str | None = None
    path: str | None = None


class _FailedError(Exception):
    def __init__(self, detail: str, next_step: str | None = None, path: str | None = None) -> None:
        super().__init__(detail)
        self.detail, self.next_step, self.path = detail, next_step, path


type _Outcome = Go | Busy | Wait


class Trials:
    def __init__(self, chunks: Chunks, concept_map: ConceptMaps, lines: Lines) -> None:
        self._chunks = chunks
        self._map = concept_map
        self._lines = lines
        self._lock = threading.RLock()
        self._do: Mapping[MapTrialStep, Callable[[MapTrialRow], _Outcome]] = {
            MapTrialStep.PASSAGES: self._passages,
            MapTrialStep.PAIRS: self._pairs,
            MapTrialStep.DATASETS: self._datasets,
            MapTrialStep.TRAINING: self._training,
            MapTrialStep.TESTS: self._tests,
        }
        self.wake: Callable[[], None] = lambda: None

    # ---- Start and stop ------------------------------------------------------------------

    def plan(self, line_id: str) -> Plan:
        coverage = self._lines.view(line_id)
        thin = sum(MapGap.PAIRS in it.gaps for it in coverage.terms)
        run = next(
            (
                it
                for it in registry.get(Training).list_runs(line_id)
                if it.state is RunState.SUCCEEDED
                and it.id not in self._runs_of_trials(line_id)
                and registry.get(Registry).find_by_run(it.id) is not None
            ),
            None,
        )
        test_set = next(
            (
                it
                for it in registry.get(Evaluation).list_test_sets(line_id)
                if it.kind is TestSetKind.QUALITY and it.open_cases
            ),
            None,
        )
        plan = Plan(line_id, run, coverage.version, test_set, thin)
        for is_missing, problem, next_step in (
            (
                not coverage.terms,
                "The concept map has no confirmed terms.",
                "Draft or import a map, and confirm its terms.",
            ),
            (
                run is None,
                "This model line has no finished training. Both runs take over its choices.",
                "Train a model for this line first.",
            ),
            (
                test_set is None,
                "This model line has no test set, so nobody can say whether the map helps.",
                "Make a test set in “Evaluation” first.",
            ),
            (
                coverage.version is None,
                "This model line has no pairs yet.",
                "Make a dataset for this line first.",
            ),
            (
                coverage.line.counted_at is None,
                "Nobody has counted yet how many pairs each term has.",
                "Press “Count” first.",
            ),
            (
                coverage.is_old,
                "The dataset or the map has changed since the last count.",
                "Press “Count” first.",
            ),
            (
                not thin,
                "Every term has enough pairs, so the map would change nothing.",
                "Raise the number of pairs that a term should have, or leave the map off.",
            ),
        ):
            if is_missing:
                return replace(plan, problem=problem, next_step=next_step)
        return plan

    def start(self, line_id: str, *, passages: int = PASSAGES, from_the_map: bool = False) -> str:
        """`from_the_map`: somebody says that the test set was made with the help of the map."""
        registry.get(Projects).require_writable(line_id)
        plan = self.plan(line_id)
        if plan.problem is not None:
            raise ConflictError(
                plan.problem, next_step=plan.next_step or "", code="curation.map_no_trial"
            )
        assert plan.run and plan.version and plan.test_set
        thin = [it.term.id for it in self._lines.view(line_id).terms if MapGap.PAIRS in it.gaps]
        with self._lock, db.session() as session:
            row = open_line(session, line_id)
            if session.scalar(_open_trials().where(MapTrialRow.line_id == line_id)) is not None:
                raise ConflictError(
                    "A comparison for this model line is running already.",
                    next_step="Wait until it ends, or stop it.",
                    code="curation.map_trial_busy",
                )
            written = session.scalar(
                sa.select(sa.func.count()).where(MapCaseRow.test_set_id == plan.test_set.id)
            )
            trial = MapTrialRow(
                id=new_id(),
                project_id=row.project_id,
                line_id=line_id,
                from_run_id=plan.run.id,
                from_dataset_id=plan.version.id,
                test_set_id=plan.test_set.id,
                test_set_version=plan.test_set.version,
                most_passages=max(1, min(passages, MOST_PASSAGES)),
                passages={},
                term_ids=thin,
                warnings=_about_the_test_set(written or 0, plan.test_set, from_the_map),
                state=MapTrialState.RUNNING,
                step=MapTrialStep.PASSAGES,
                reason=None,
                next_step=None,
                screen_path=None,
                sides={side: {} for side in MapSide},
                result=None,
                decision=None,
                decided_by=None,
                decided_at=None,
                started_by=_ACTOR.dump_python(
                    registry.get(Security).identity.current(), mode="json"
                ),
                started_at=utc_now(),
                ended_at=None,
            )
            session.add(trial)
            log(
                session,
                row,
                "curation.map_trial_started",
                {
                    "trial_id": trial.id,
                    "from_run_id": plan.run.id,
                    "test_set_id": plan.test_set.id,
                    "passage_count": trial.most_passages,
                },
            )
            trial_id = trial.id
        self.wake()
        return trial_id

    def get(self, trial_id: str, line_id: str | None = None) -> MapTrialRow:
        with db.read_session() as session:
            row = session.get(MapTrialRow, trial_id)
        if row is None or line_id not in (None, row.line_id):
            raise NotFoundError(
                "This comparison is not known.",
                next_step="Load the list again.",
                code="curation.map_trial_not_found",
            )
        return row

    def of_line(self, line_id: str) -> list[MapTrialRow]:
        """The newest first."""
        with db.read_session() as session:
            return list(
                session.scalars(
                    sa.select(MapTrialRow)
                    .where(MapTrialRow.line_id == line_id)
                    .order_by(MapTrialRow.id.desc())
                )
            )

    def cancel(self, line_id: str, trial_id: str) -> None:
        """What was made so far stays: datasets, trainings and versions can be of use without it."""
        with self._lock:
            row = self.get(trial_id, line_id)
            if row.state not in OPEN:
                return
            for side in row.sides.values():
                if (run_id := side.get("run_id")) and not registry.get(Training).get_run(
                    run_id
                ).ended_at:
                    registry.get(Training).cancel(run_id)
                if (test_id := side.get("test_id")) and not registry.get(Evaluation).get_run(
                    test_id
                ).is_finished:
                    registry.get(Evaluation).cancel_run(test_id)
            self._end(row.id, MapTrialState.CANCELLED, f"{actor()} stopped it.")

    # ---- The switch ----------------------------------------------------------------------

    def switch(self, line_id: str, *, on: bool) -> None:
        """Turn the map on or off for a model line. On needs a comparison that speaks for it."""
        last = next((it for it in self.of_line(line_id) if it.state == MapTrialState.DONE), None)
        verdict = (
            None if last is None or last.result is None else MapVerdict(last.result["verdict"])
        )
        if on and verdict not in (MapVerdict.HELPS, MapVerdict.MIXED):
            raise ConflictError(
                "The map stays off. "
                + (
                    "Nobody has compared yet whether it helps."
                    if verdict is None
                    else SAID[verdict]
                ),
                next_step="Compare a run with the map against one without it.",
                code="curation.map_not_proven",
            )
        with db.session() as session:
            row = open_line(session, line_id)
            self._set(session, row, last, MapDecision.ON if on else MapDecision.OFF, actor())

    @staticmethod
    def _set(
        session: Session,
        row: MapLineRow,
        trial: MapTrialRow | None,
        decision: MapDecision,
        who: str,
    ) -> None:
        now = utc_now()
        row.uses_map = decision is MapDecision.ON
        row.trial_id = trial.id if trial else None
        verdict = trial.result["verdict"] if trial and trial.result else None
        row.reason = (
            f"{who} turned the map {decision.value}."
            if verdict is None or verdict == MapVerdict.MIXED or who != THE_APP.name
            else SAID[MapVerdict(verdict)]
        )
        row.changed_by, row.changed_at = who, now
        if trial is not None:
            stored = session.get_one(MapTrialRow, trial.id)
            stored.decision, stored.decided_by, stored.decided_at = decision, who, now
        log(
            session,
            row,
            "curation.map_switched",
            {
                "on": row.uses_map,
                "trial_id": row.trial_id,
                "verdict": verdict,
                "by_the_result": who == THE_APP.name,
            },
        )

    # ---- What the map does where it is on -------------------------------------------------

    def write_pairs(self, line_id: str, passages: int) -> str:
        """Let the teacher write pairs from passages about thin terms. Returns the draft with them."""
        registry.get(Projects).require_writable(line_id)
        coverage = self._lines.view(line_id)
        row, version = coverage.line, coverage.version
        if not row.uses_map:
            raise ConflictError(
                f"The map is off for this model line. {row.reason}",
                next_step="Compare a run with the map against one without it.",
                code="curation.map_off",
            )
        thin = [it.term.id for it in coverage.terms if MapGap.PAIRS in it.gaps]
        chosen: list[str] = []
        if version is not None:
            free = self._free(row.project_id, version.id)
            places = _places(self._map.confirmed(row.project_id), set(thin), free)
            chosen = by_terms(places, thin, passages)
        if version is None or not chosen:
            raise ConflictError(
                "No passage without a pair speaks of a thin term.",
                next_step="Count again, or add documents about these terms.",
                code="curation.map_no_passage",
            )
        datasets = registry.get(Datasets)
        if version.state is VersionState.DRAFT:
            draft = version
        else:
            draft = datasets.create_draft(
                project_id=row.project_id, line_id=line_id, parent_version_id=version.id
            )
        datasets.start_pairs(draft.id, chunk_ids=chosen, like_version_id=version.id)
        with db.session() as session:
            log(
                session,
                open_line(session, line_id),
                "curation.map_pairs_started",
                {"dataset_version_id": draft.id, "passage_count": len(chosen)},
            )
        return draft.id

    def _free(self, project_id: str, version_id: str) -> dict[str, list[str]]:
        """The passages of each document that no pair of this version was made from."""
        used = {
            it.chunk_id
            for row in registry.get(Datasets).iter_rows(version_id)
            for it in row.citations
        }
        cuts = list(self._chunks.today(project_id).fresh.values())
        return {
            document_id: left
            for document_id, ids in chunk_ids_of(cuts).items()
            if (left := [it for it in ids if it not in used])
        }

    # ---- The clockwork -------------------------------------------------------------------

    def tick(self) -> None:
        with jobs.as_caller(None):
            self._lines.catch_up()
        with db.read_session() as session:
            open_ids = list(session.scalars(_open_trials().order_by(MapTrialRow.id)))
        for trial_id in open_ids:
            with self._lock, jobs.as_caller(None):
                self._work(trial_id)

    def _work(self, trial_id: str) -> None:
        while True:
            row = self.get(trial_id)
            if row.state not in OPEN:
                return
            step = MapTrialStep(row.step)
            try:
                outcome = self._do[step](row)
            except (GateOpenError, VersionNotReadyError) as error:
                dataset = next((it.get("dataset_version_id") for it in row.sides.values()), None)
                outcome = Wait(
                    error.detail,
                    getattr(error, "next_step", None),
                    getattr(error, "screen_path", None) or f"/datasets/versions/{dataset}",
                )
            except Exception as error:
                detail = getattr(error, "detail", None)
                if detail is None:
                    _log.exception("The comparison %s had an error", trial_id)
                self._end(
                    trial_id,
                    MapTrialState.FAILED,
                    detail or "The app had an error. The log of the engine has more.",
                    getattr(error, "next_step", None),
                    getattr(error, "path", None),
                )
                return
            if isinstance(outcome, Go) and step is STEPS[-1]:
                return  # `_finish` has stored the result.
            with db.session() as session:
                stored = session.get_one(MapTrialRow, trial_id)
                stored.state, stored.next_step, stored.screen_path = (
                    MapTrialState.RUNNING,
                    None,
                    None,
                )
                match outcome:
                    case Busy(says=says):
                        stored.reason = says
                    case Wait():
                        stored.state, stored.reason = MapTrialState.WAITING, outcome.reason
                        stored.next_step, stored.screen_path = outcome.next_step, outcome.path
                    case Go():
                        stored.reason, stored.step = None, STEPS[STEPS.index(step) + 1]
            if not isinstance(outcome, Go):
                return

    def _keep(self, row: MapTrialRow, side: MapSide, **what: Any) -> None:
        """Store at once what a side has started."""
        with db.session() as session:
            stored = session.get_one(MapTrialRow, row.id)
            stored.sides = stored.sides | {side: stored.sides[side] | what}
            row.sides = stored.sides

    def _end(
        self,
        trial_id: str,
        state: MapTrialState,
        reason: str | None,
        next_step: str | None = None,
        path: str | None = None,
    ) -> None:
        with db.session() as session:
            row = session.get_one(MapTrialRow, trial_id)
            row.state, row.reason, row.next_step = state, reason, next_step
            row.screen_path, row.ended_at = path, utc_now()
            log(
                session,
                open_line(session, row.line_id),
                "curation.map_trial_ended",
                {"trial_id": trial_id, "state": state, "step": row.step},
            )

    # ---- The steps -----------------------------------------------------------------------

    def _passages(self, row: MapTrialRow) -> _Outcome:
        """The same number for both sides, and none that has a pair already."""
        map = self._map.confirmed(row.project_id)
        free = self._free(row.project_id, row.from_dataset_id)
        with_map = by_terms(_places(map, set(row.term_ids), free), row.term_ids, row.most_passages)
        if not with_map:
            raise _FailedError(
                "No passage without a pair speaks of a thin term, so the map would change nothing.",
                "Add documents about these terms, or mark the terms as not needed.",
            )
        without = [chunk_id for _, chunk_id in spread(free, len(with_map))]
        if set(with_map) == set(without):
            raise _FailedError(
                "Both models would get pairs from the same passages, because almost no other passage "
                "is left without a pair.",
                "Choose fewer passages, or add documents.",
            )
        cases = _cases_about(row, map)
        warnings = list(row.warnings)
        if not cases:
            warnings.append(
                "No open test case speaks of a term that gets new pairs. So the test can hardly show "
                "whether the map helps."
            )
        with db.session() as session:
            stored = session.get_one(MapTrialRow, row.id)
            stored.passages = {MapSide.WITH: with_map, MapSide.WITHOUT: without}
            stored.warnings = warnings
        return Go()

    def _pairs(self, row: MapTrialRow) -> _Outcome:
        datasets = registry.get(Datasets)
        busy = []
        for side in MapSide:
            made = row.sides[side]
            if "dataset_version_id" not in made:
                line = registry.get(Projects).get_line(row.line_id)
                draft = datasets.create_draft(
                    project_id=row.project_id,
                    name=f"{line.name}, {NAMES[side]}, {row.started_at:%Y-%m-%d %H:%M}",
                    line_id=row.line_id,
                )
                self._keep(row, side, dataset_version_id=draft.id)
            version_id = row.sides[side]["dataset_version_id"]
            if "work_id" not in made:
                # The engine can have stopped halfway, so only what is missing is added.
                there = {it.content_digest for it in datasets.iter_rows(version_id)}
                datasets.add_rows(
                    version_id,
                    (
                        copy_of(it)
                        for it in datasets.iter_rows(row.from_dataset_id)
                        if it.content_digest not in there and it.split is not Split.TEST
                    ),
                )
                work_id = datasets.start_pairs(
                    version_id, chunk_ids=row.passages[side], like_version_id=row.from_dataset_id
                )
                self._keep(row, side, work_id=work_id)
            work = datasets.work(row.sides[side]["work_id"])
            if work.state in ("queued", "running"):
                busy.append(f"{NAMES[side]}: {work.done:,} of {work.total:,}")
            elif work.state != "succeeded":
                raise _FailedError(
                    f"The pairs for the run {NAMES[side]} could not be written. "
                    f"{work.problem or ''}".strip(),
                    work.next_step,
                    f"/datasets/versions/{version_id}",
                )
        return Busy(f"A teacher writes pairs. {'; '.join(busy)}.") if busy else Go()

    def _datasets(self, row: MapTrialRow) -> _Outcome:
        datasets = registry.get(Datasets)
        busy = False
        for side in MapSide:
            made = row.sides[side]
            version = datasets.get_version(made["dataset_version_id"])
            if version.state is VersionState.FROZEN:
                continue
            result = datasets.support_result(version.id)
            if result.waiting and not result.is_running:
                if made.get("was_checked"):
                    raise _FailedError(
                        result.problem or "Some rows could not be compared with their passages.",
                        result.next_step,
                        f"/datasets/versions/{version.id}",
                    )
                datasets.start_support_check(version.id)
                self._keep(row, side, was_checked=True)
                result = datasets.support_result(version.id)
            if result.waiting or result.is_running:
                busy = True
                continue
            frozen = datasets.freeze(version.id)
            self._keep(row, side, dataset_version_id=frozen.id, draft_id=version.id)
            if frozen.id != version.id:
                # An earlier comparison has made the same rows. Our draft is only in the way.
                with contextlib.suppress(UnderHoldError):
                    datasets.delete_version(version.id)
        if busy:
            return Busy("The new pairs are compared with their passages.")
        both = [datasets.get_version(row.sides[it]["dataset_version_id"]) for it in MapSide]
        if both[0].digest == both[1].digest:
            raise _FailedError("Both datasets have the same rows, so there is nothing to compare.")
        before = datasets.get_version(row.from_dataset_id)
        copied = before.row_count - before.rows_by_split.get(Split.TEST, 0)
        new = [it.row_count - copied for it in both]
        if abs(new[0] - new[1]) > UNEVEN * max(new):
            self._warn(
                row,
                f"The run with the map got {new[0]:,} new pairs, and the one without it "
                f"{new[1]:,}. Both are trained with the same number of steps.",
            )
        return Go()

    def _training(self, row: MapTrialRow) -> _Outcome:
        datasets, training = registry.get(Datasets), registry.get(Training)
        both = {it: datasets.get_version(row.sides[it]["dataset_version_id"]) for it in MapSide}
        open_gates = []
        for side, version in both.items():
            if "run_id" not in row.sides[side]:
                try:
                    datasets.require_trainable(version.id)
                except GateOpenError as error:
                    open_gates.append(error)
        if open_gates:
            # Ask for both decisions at once, and start nothing before.
            raise open_gates[0]
        for side, version in both.items():
            if "run_id" in row.sides[side]:
                continue
            spec = self._spec(row, side, both)
            run = self._already_launched(row, version) or training.launch(
                spec, project_id=row.project_id, line_id=row.line_id
            )
            self._keep(row, side, run_id=run.id)
        runs = {it: training.get_run(row.sides[it]["run_id"]) for it in MapSide}
        for side, run in runs.items():
            path = f"/training/runs/{run.id}"
            if run.state in (RunState.FAILED, RunState.CANCELLED):
                how = "failed" if run.state is RunState.FAILED else "was stopped"
                raise _FailedError(
                    f"The training {NAMES[side]} {how}, so there is no comparison. "
                    f"{run.reason or ''}".strip(),
                    run.next_step or "Look at the training, and start a new comparison.",
                    path,
                )
            if run.state is RunState.PAUSED:
                return Wait(
                    run.reason or "Somebody paused the training.",
                    run.next_step or "Open the training, and let it go on.",
                    path,
                )
        open_ = [it for it, run in runs.items() if run.state is not RunState.SUCCEEDED]
        if open_:
            return Busy(
                f"{'Both models are' if len(open_) == 2 else 'The second model is'} trained."
            )
        differences = _differences({it: training.record(run.id) for it, run in runs.items()})
        if differences:
            raise _FailedError(
                "The two trainings differ in more than the map, so there is no comparison: "
                f"{', '.join(differences)}.",
                "Start a new comparison.",
            )
        for side, run in runs.items():
            found = registry.get(Registry).find_by_run(run.id)
            if found is None:
                if run.ended_at is None or utc_now() - run.ended_at < REGISTERED_WITHIN:
                    return Busy("The result of the training is signed.")
                raise _FailedError(
                    f"No version was made from the training {NAMES[side]}.",
                    "Open the training, and look at its result.",
                    f"/training/runs/{run.id}",
                )
            self._keep(row, side, version_id=found.id, version_name=found.name)
        return Go()

    def _spec(
        self, row: MapTrialRow, side: MapSide, both: Mapping[MapSide, DatasetVersion]
    ) -> RunSpec:
        """The choices of the earlier run. Only the rows are others, and the name."""
        was = registry.get(Training).get_run(row.from_run_id).spec
        version = both[side]
        fewest = min(it.rows_by_split.get(Split.TRAIN, it.row_count) for it in both.values())
        ref = DatasetRef(version_id=version.id, digest=version.digest or "")
        stages = tuple(
            stage.model_copy(
                update={
                    "dataset": ref,
                    # The larger dataset does not get more training.
                    "settings": stage.settings.model_copy(
                        update={"max_steps": stage.settings.max_steps or _steps(stage, fewest)}
                    ),
                }
            )
            for stage in was.stages
            if (RowKind.PREFERENCE if stage.method.compares else RowKind.CHAT) in version.kinds
        )
        if not stages:
            raise _FailedError("The new rows do not fit the method of the earlier training.")
        line = registry.get(Projects).get_line(row.line_id)
        name = f"{line.name[:120]}, {NAMES[side]}"
        new = was.model_copy(update={"name": name, "stages": stages})
        return RunSpec.model_validate(new.model_dump(by_alias=True))

    @staticmethod
    def _already_launched(row: MapTrialRow, version: DatasetVersion) -> Run | None:
        """The engine stopped between the start of a training and the note about it. A training of an
        earlier comparison does not count, also when the rows are the same: it may have failed."""
        for run in registry.get(Training).list_runs(row.line_id):
            if run.created_at >= row.started_at and any(
                stage.dataset.version_id == version.id for stage in run.spec.stages
            ):
                return run
        return None

    def _tests(self, row: MapTrialRow) -> _Outcome:
        evaluation = registry.get(Evaluation)
        tests: dict[MapSide, EvaluationRun] = {}
        for side in MapSide:
            if "test_id" not in row.sides[side]:
                run = evaluation.run(
                    row.test_set_id,
                    Subject.version(row.sides[side]["version_id"]),
                    test_set_version=row.test_set_version,
                    trigger="A comparison of the concept map",
                    idempotency_key=f"concept-map:{row.id}:{side}",
                )
                self._keep(row, side, test_id=run.id)
            tests[side] = evaluation.get_run(row.sides[side]["test_id"])
        for side, run in tests.items():
            path = f"/evaluation/runs/{run.id}"
            if run.state in (TestState.FAILED, TestState.CANCELLED):
                how = "failed" if run.state is TestState.FAILED else "was stopped"
                raise _FailedError(
                    f"The test of the model {NAMES[side]} {how}, so there is no comparison. "
                    f"{run.failure_reason or ''}".strip(),
                    "Look at the test, and start a new comparison.",
                    path,
                )
            if run.state is TestState.PAUSED:
                return Wait(
                    run.failure_reason or "Somebody paused the test.",
                    "Open the test, and let it go on.",
                    path,
                )
        if any(run.state is not TestState.SUCCEEDED for run in tests.values()):
            done = sum(run.cases_done for run in tests.values())
            total = sum(run.cases_total for run in tests.values())
            return Busy(f"Both models answer the test cases ({done:,} of {total:,}).")
        found = evaluation.compare_runs(tests[MapSide.WITH].id, tests[MapSide.WITHOUT].id)
        if found.overall.difference is Difference.NOT_COMPARABLE:
            raise _FailedError(found.overall.detail)
        self._finish(row, tests, found)
        return Go()

    def _finish(
        self, row: MapTrialRow, tests: Mapping[MapSide, EvaluationRun], found: RunComparison
    ) -> None:
        verdict = verdict_of(found)
        result = {
            "verdict": verdict,
            "overall": _numbers(found.overall),
            "slices": {name: _numbers(it) for name, it in sorted(found.slices.items())},
            "scores": {side: _score(run) for side, run in tests.items()},
        }
        with db.session() as session:
            stored = session.get_one(MapTrialRow, row.id)
            stored.state, stored.reason, stored.ended_at = (
                MapTrialState.DONE,
                SAID[verdict],
                utc_now(),
            )
            stored.result = result
            line = open_line(session, row.line_id)
            log(
                session,
                line,
                "curation.map_trial_ended",
                {
                    "trial_id": row.id,
                    "state": MapTrialState.DONE,
                    "verdict": verdict,
                    "change": f"{found.overall.change or 0:+.3f}",
                    "case_count": found.overall.cases,
                },
            )
            if verdict is MapVerdict.MIXED:
                # Nobody has decided yet, so the map is off until then.
                line.uses_map, line.trial_id, line.reason = False, row.id, SAID[verdict]
                line.changed_by, line.changed_at = THE_APP.name, utc_now()
            else:
                decision = MapDecision.ON if verdict is MapVerdict.HELPS else MapDecision.OFF
                self._set(session, line, stored, decision, THE_APP.name)

    def _warn(self, row: MapTrialRow, text: str) -> None:
        with db.session() as session:
            stored = session.get_one(MapTrialRow, row.id)
            if text not in stored.warnings:
                stored.warnings = [*stored.warnings, text]

    @staticmethod
    def _runs_of_trials(line_id: str) -> set[str]:
        with db.read_session() as session:
            sides = session.scalars(
                sa.select(MapTrialRow.sides).where(MapTrialRow.line_id == line_id)
            )
            return {str(it["run_id"]) for both in sides for it in both.values() if "run_id" in it}


def verdict_of(found: RunComparison) -> MapVerdict:
    """The map has to be better by more than chance. "Better" and "worse" say just that."""
    slices = [it.difference for it in found.slices.values()]
    overall = found.overall.difference
    if overall is Difference.WORSE and Difference.BETTER not in slices:
        return MapVerdict.HARMS
    helps = overall is Difference.BETTER or Difference.BETTER in slices
    harms = overall is Difference.WORSE or Difference.WORSE in slices
    if helps and harms:
        return MapVerdict.MIXED
    if overall is Difference.BETTER:
        return MapVerdict.HELPS
    return MapVerdict.HARMS if harms else MapVerdict.NOT_CLEAR


def by_terms(places: Mapping[str, Sequence[str]], term_ids: Sequence[str], most: int) -> list[str]:
    """One passage for each thin term, then a second one, and so on. Those with the fewest pairs first."""
    chosen: dict[str, None] = {}
    turn = 0
    while len(chosen) < most:
        this_turn = [places[it][turn] for it in term_ids if turn < len(places.get(it, ()))]
        if not this_turn:
            break
        for chunk_id in this_turn:
            if len(chosen) < most:
                chosen[chunk_id] = None
        turn += 1
    return list(chosen)


def _places(
    map: ConceptMap, term_ids: set[str], free: Mapping[str, Sequence[str]]
) -> dict[str, list[str]]:
    """The free passages that speak of each of these terms."""
    find = TermsIn(map)
    found: defaultdict[str, list[str]] = defaultdict(list)
    ids = sorted(chunk_id for some in free.values() for chunk_id in some)
    with db.read_session() as session:
        for some in batched(ids, 500):
            for chunk in session.scalars(
                sa.select(ChunkRow).where(ChunkRow.id.in_(some)).order_by(ChunkRow.id)
            ):
                for term_id in find(own_text(chunk)) & term_ids:
                    found[term_id].append(chunk.id)
    return found


def _cases_about(row: MapTrialRow, map: ConceptMap) -> int:
    find, wanted = TermsIn(map), set(row.term_ids)
    _, cases = test_cases(row.test_set_id, row.test_set_version)
    return sum(bool(find(text) & wanted) for text in cases)


def _about_the_test_set(written: int, test_set: TestSet, from_the_map: bool) -> list[str]:
    if from_the_map:
        return [
            "The test set was made with the help of the same map. That favours the map, so the result "
            "says less than it seems."
        ]
    if written:
        return [
            f"{written:,} of {test_set.open_cases:,} open test cases were written because the map showed "
            "a gap. That favours the map, so the result says less than it seems."
        ]
    return []


def _steps(stage: Any, rows: int) -> int:
    settings = stage.settings
    a_step = settings.batch_size * settings.gradient_accumulation
    return max(1, math.ceil(math.ceil(rows / a_step) * settings.epochs))


def _differences(records: Mapping[MapSide, RunRecord | None]) -> list[str]:
    """What the two trainings did not have in common, besides their rows."""
    one, other = records[MapSide.WITH], records[MapSide.WITHOUT]
    if one is None or other is None:
        return ["one of them has no record"]
    pairs = {
        "the base model": (one.base_model, other.base_model),
        "the files of the base model": (one.base_weights_digest, other.base_weights_digest),
        "the seed": (one.seed, other.seed),
        "the number of steps": (one.steps, other.steps),
        "the size of the weights": (one.weights_bits, other.weights_bits),
        "the number format": (one.compute, other.compute),
        "the adapter they went on from": (one.start_from, other.start_from),
    }
    return [name for name, (a, b) in pairs.items() if a != b]


def _numbers(it: PairedComparison) -> dict[str, Any]:
    return asdict(it) | {"difference": it.difference.value}


def _score(run: EvaluationRun) -> dict[str, Any] | None:
    return None if run.score is None else asdict(run.score)


def copy_of(row: DatasetRow) -> NewRow:
    return NewRow(
        kind=row.kind,
        messages=row.messages,
        origin=row.origin,
        chosen=row.chosen,
        rejected=row.rejected,
        tools=row.tools,
        category=row.category,
        split=row.split,
        purpose=row.purpose,
        synthetic=row.synthetic,
        citations=row.citations,
        teacher=row.teacher,
        written_by=row.written_by,
        preference=row.preference,
    )


def _open_trials() -> sa.Select[str]:
    return sa.select(MapTrialRow.id).where(MapTrialRow.state.in_([it.value for it in OPEN]))
