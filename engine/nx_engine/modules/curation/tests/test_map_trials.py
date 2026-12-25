"""One run with the concept map against one without it (CUR-13). All texts and results are made up."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nx_engine.contracts.datasets import Citation, Split, VersionState
from nx_engine.contracts.evaluation import CaseChange, Difference, RunComparison, Subject
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.training import RunState
from nx_engine.core import db
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.modules.curation.coverage import LineSettings
from nx_engine.modules.curation.models import MapTrialRow
from nx_engine.modules.curation.service import CurationService
from nx_engine.modules.curation.trials import (
    MapDecision,
    MapSide,
    MapTrialState,
    MapTrialStep,
    MapVerdict,
    by_terms,
    verdict_of,
)

from .a_line import EXCESS, LINE, OTHER, RIDER, TEST_SET, ALine
from .conftest import PROJECT, AddDocument, logged


class Compared(ALine):
    """Takes a comparison through its steps."""

    trial_id = ""

    def start(self, **how: Any) -> MapTrialRow:
        self.trial_id = self.service.trials.start(LINE, **how)
        return self.tick()

    def tick(self) -> MapTrialRow:
        self.service.trials.tick()
        return self.trial

    @property
    def trial(self) -> MapTrialRow:
        return self.service.trials.get(self.trial_id)

    def train(self) -> None:
        """Both trainings end, and their versions are registered."""
        self.clock.now += 10_000
        for side in self.trial.sides.values():
            self.register(side["run_id"])

    def result(self, with_map: int, without: int, cases: int = 200) -> None:
        for side, passed in ((MapSide.WITH, with_map), (MapSide.WITHOUT, without)):
            version = self.registry.find_by_run(self.trial.sides[side]["run_id"])
            assert version is not None
            self.evaluation.set_result(version.id, passed=passed, cases=cases)

    def compare(self, with_map: int, without: int, **how: Any) -> MapTrialRow:
        """The whole way at once."""
        self.start(**how)
        self.train()
        self.result(with_map, without)
        return self.tick()

    def texts(self, side: MapSide) -> list[str]:
        """The passages that new pairs of this side were made from."""
        return [self.chunks[it].text.split("\n")[-1] for it in self.trial.passages[side]]

    @property
    def is_on(self) -> bool:
        return self.service.uses_concept_map(LINE)


@pytest.fixture
def line(service: CurationService, add: AddDocument) -> Compared:
    here = Compared(service, add)
    here.ready()
    return here


# ---- What is the same on both sides ----------------------------------------------------------


def test_both_sides_differ_only_in_the_passages_that_the_map_chose(line: Compared) -> None:
    trial = line.start()
    assert (trial.state, trial.step) == (MapTrialState.RUNNING, MapTrialStep.TRAINING)
    # With the map: every passage about a thin term. Without it: as many, from all documents.
    assert sorted(line.texts(MapSide.WITH)) == sorted([*EXCESS, *RIDER])
    assert len(line.texts(MapSide.WITHOUT)) == 7
    assert any(it in OTHER for it in line.texts(MapSide.WITHOUT))

    runs = {it: line.training.get_run(trial.sides[it]["run_id"]).spec for it in MapSide}
    one, other = (
        runs[it].model_dump(exclude={"name": True, "stages": {0: {"dataset"}}}) for it in MapSide
    )
    assert one == other
    was = line.training.get_run(trial.from_run_id).spec
    assert (one["seed"], one["base_model"]) == (was.seed, was.base_model.model_dump())
    assert [it.stages[0].settings.max_steps for it in runs.values()] == [3, 3]

    for side in MapSide:
        version = line.datasets.get_version(trial.sides[side]["dataset_version_id"])
        assert version.state is VersionState.FROZEN
        assert version.rows_by_split == {Split.TRAIN: 14}  # 7 copies and 7 new ones, no test row
    assert line.service.lines.view(LINE).version == line.datasets.get_version(trial.from_dataset_id)


def test_the_passages_of_the_thinnest_term_come_first(line: Compared) -> None:
    line.start(passages=3)
    # "excess" has no pair, "rider" has one. Then it is the turn of "excess" again.
    chosen = line.texts(MapSide.WITH)
    assert [it in EXCESS for it in chosen] == [True, False, True] and chosen[1] in RIDER
    assert by_terms({"a": ["1", "2"], "b": ["1", "3"]}, ["a", "b", "c"], 9) == ["1", "2", "3"]


def test_a_passage_that_has_a_pair_is_not_used_again(line: Compared) -> None:
    line.compare(150, 120)
    draft = line.service.trials.write_pairs(LINE, 2)
    assert _passages(line, draft) == 2
    line.want(version_id=draft)
    assert line.service.trials.write_pairs(LINE, 2) == draft
    assert _passages(line, draft) == 4


def _passages(line: Compared, version_id: str) -> int:
    """How many different passages the pairs come from, when each has given one pair."""
    used = [it.citations[0].chunk_id for it in line.datasets.iter_rows(version_id) if it.citations]
    assert len(used) == len(set(used))
    return len(used)


# ---- The result and what follows from it ------------------------------------------------------


def test_a_clearly_better_run_turns_the_map_on_and_is_kept_with_the_line(line: Compared) -> None:
    trial = line.compare(180, 150)
    assert trial.state == MapTrialState.DONE and trial.result is not None
    assert trial.result["verdict"] == MapVerdict.HELPS
    assert trial.result["overall"]["fixed"] == 30
    assert trial.result["scores"][MapSide.WITH]["passed"] == 180
    assert (trial.decision, trial.decided_by) == (MapDecision.ON, THE_APP.name)
    assert line.is_on
    row = line.service.lines.row(LINE)
    assert (row.trial_id, row.uses_map) == (trial.id, True)
    done = [it.action for it in logged()]
    assert done[:2] == ["curation.map_switched", "curation.map_trial_ended"]


@pytest.mark.parametrize(
    ("with_map", "without", "verdict"),
    [
        (152, 150, MapVerdict.NOT_CLEAR),
        (150, 150, MapVerdict.NOT_CLEAR),
        (140, 160, MapVerdict.HARMS),
    ],
)
def test_without_a_clear_gain_the_map_stays_off(
    line: Compared, with_map: int, without: int, verdict: MapVerdict
) -> None:
    trial = line.compare(with_map, without)
    assert trial.result is not None and trial.result["verdict"] == verdict
    assert trial.decision == MapDecision.OFF and not line.is_on
    with pytest.raises(ConflictError) as refused:
        line.service.trials.switch(LINE, on=True)
    assert refused.value.code == "curation.map_not_proven"
    with pytest.raises(ConflictError):
        line.service.trials.write_pairs(LINE, 3)


def test_a_map_that_was_on_goes_off_when_a_later_comparison_is_not_clear(line: Compared) -> None:
    line.compare(180, 150)
    assert line.is_on
    line.compare(150, 150)
    assert not line.is_on


def test_when_it_helps_here_and_harms_there_a_person_decides(
    line: Compared, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = line.evaluation.compare_runs

    def compare_runs(run_id: str, reference_run_id: str) -> RunComparison:
        found = before(run_id, reference_run_id)
        slices = {
            "Motor": replace(found.overall, difference=Difference.BETTER),
            "Travel": replace(found.overall, difference=Difference.WORSE),
        }
        return replace(found, slices=slices)

    monkeypatch.setattr(line.evaluation, "compare_runs", compare_runs)
    trial = line.compare(150, 150)
    assert trial.result is not None and trial.result["verdict"] == MapVerdict.MIXED
    # Both are shown, and until somebody decides the map is off.
    shown = {name: it["difference"] for name, it in trial.result["slices"].items()}
    assert shown == {"Motor": Difference.BETTER, "Travel": Difference.WORSE}
    assert trial.decision is None and not line.is_on
    line.service.trials.switch(LINE, on=True)
    assert line.is_on
    assert (line.trial.decision, line.trial.decided_by) != (None, THE_APP.name)
    line.service.trials.switch(LINE, on=False)
    assert not line.is_on and line.trial.decision == MapDecision.OFF


BETTER, WORSE, SAME = Difference.BETTER, Difference.WORSE, Difference.NO_CLEAR_DIFFERENCE
FEW = Difference.NOT_ENOUGH_CASES


@pytest.mark.parametrize(
    ("overall", "slices", "verdict"),
    [
        (BETTER, [SAME, FEW], MapVerdict.HELPS),
        (BETTER, [WORSE], MapVerdict.MIXED),
        (WORSE, [BETTER], MapVerdict.MIXED),
        (SAME, [BETTER, WORSE], MapVerdict.MIXED),
        (SAME, [BETTER, SAME], MapVerdict.NOT_CLEAR),
        (SAME, [WORSE], MapVerdict.HARMS),
        (WORSE, [], MapVerdict.HARMS),
        (FEW, [], MapVerdict.NOT_CLEAR),
    ],
)
def test_what_a_comparison_says_about_the_map(
    line: Compared, overall: Difference, slices: list[Difference], verdict: MapVerdict
) -> None:
    run = line.evaluation.run(TEST_SET, Subject.version("sample"))
    sample = line.evaluation.compare_runs(run.id, run.id).overall
    found = RunComparison(
        overall=replace(sample, difference=overall),
        slices={str(n): replace(sample, difference=it) for n, it in enumerate(slices)},
    )
    assert verdict_of(found) is verdict


# ---- What can go wrong -------------------------------------------------------------------------


def test_when_one_run_fails_nothing_is_compared(line: Compared) -> None:
    trial = line.start()
    line.training.cancel(trial.sides[MapSide.WITHOUT]["run_id"])
    trial = line.tick()
    assert trial.state == MapTrialState.FAILED
    assert "without the concept map was stopped" in (trial.reason or "")
    assert trial.result is None and trial.decision is None and not line.is_on
    assert line.tick().ended_at == trial.ended_at
    assert trial.screen_path == f"/training/runs/{trial.sides[MapSide.WITHOUT]['run_id']}"


def test_after_a_failed_run_a_new_comparison_trains_again(line: Compared) -> None:
    failed = line.start()
    line.training.cancel(failed.sides[MapSide.WITH]["run_id"])
    line.tick()
    trial = line.compare(180, 150)
    assert trial.state == MapTrialState.DONE
    assert trial.sides[MapSide.WITH]["run_id"] != failed.sides[MapSide.WITH]["run_id"]
    # The made-up teacher wrote the same pairs again, so the datasets are the same. No draft is left.
    left = [it.id for it in line.datasets.versions.values() if it.state is VersionState.DRAFT]
    assert left == []


def test_when_one_test_fails_nothing_is_compared(line: Compared) -> None:
    line.evaluation.finish_at_once = False
    line.start()
    line.train()
    trial = line.tick()
    assert trial.state == MapTrialState.RUNNING and "0 of 400" in (trial.reason or "")
    tests = {it: trial.sides[it]["test_id"] for it in MapSide}
    line.evaluation.finish(tests[MapSide.WITH])
    line.evaluation.finish(tests[MapSide.WITHOUT], failure_reason="Sample: no memory left.")
    trial = line.tick()
    assert trial.state == MapTrialState.FAILED and "no memory left" in (trial.reason or "")
    assert trial.result is None and not line.is_on


def test_two_trainings_that_differ_in_more_than_the_map_are_not_compared(
    line: Compared, monkeypatch: pytest.MonkeyPatch
) -> None:
    trial = line.start()
    before = line.training.record

    def record(run_id: str) -> Any:
        found = before(run_id)
        assert found is not None
        is_with = run_id == trial.sides[MapSide.WITH]["run_id"]
        return found.model_copy(update={"seed": 7, "steps": 60 if is_with else 59})

    monkeypatch.setattr(line.training, "record", record)
    line.train()
    trial = line.tick()
    assert trial.state == MapTrialState.FAILED and "the number of steps" in (trial.reason or "")


def test_a_paused_training_waits_for_a_person_and_then_goes_on(line: Compared) -> None:
    trial = line.start()
    run_id = trial.sides[MapSide.WITH]["run_id"]
    line.training.pause(run_id)
    trial = line.tick()
    assert trial.state == MapTrialState.WAITING and trial.next_step
    line.training.resume(run_id)
    assert line.tick().state == MapTrialState.RUNNING


def test_a_version_that_is_registered_later_is_waited_for(line: Compared) -> None:
    line.start()
    line.clock.now += 10_000
    trial = line.tick()
    ended = line.training.get_run(trial.sides[MapSide.WITH]["run_id"]).ended_at
    assert ended is not None
    assert (trial.state, trial.step) == (MapTrialState.RUNNING, MapTrialStep.TRAINING) or (
        "No version was made" in (trial.reason or "")
    )


def test_after_a_restart_nothing_is_started_twice(line: Compared) -> None:
    trial = line.start()
    versions, runs = len(line.datasets.versions), len(line.training.list_runs(LINE))
    # As if the engine had stopped before it wrote down what it had started.
    with db.session() as session:
        row = session.get_one(MapTrialRow, trial.id)
        row.sides = {
            side: {key: it for key, it in made.items() if key != "run_id"}
            for side, made in row.sides.items()
        }
    again = line.tick()
    assert again.sides == trial.sides
    assert len(line.training.list_runs(LINE)) == runs
    assert len(line.datasets.versions) == versions


def test_somebody_can_stop_it_and_the_trainings_stop_too(line: Compared) -> None:
    trial = line.start()
    with pytest.raises(ConflictError):
        line.service.trials.start(LINE)
    line.service.trials.cancel(LINE, trial.id)
    line.service.trials.cancel(LINE, trial.id)
    assert line.tick().state == MapTrialState.CANCELLED
    states = {line.training.get_run(it["run_id"]).state for it in trial.sides.values()}
    assert states == {RunState.CANCELLED}
    line.start()
    with pytest.raises(NotFoundError):
        line.service.trials.get(trial.id, "another line")


# ---- What a person has to know about it ----------------------------------------------------------


def test_a_test_set_that_was_made_from_the_map_gives_a_warning(line: Compared) -> None:
    assert line.start().warnings == []
    line.service.trials.cancel(LINE, line.trial_id)
    assert "favours the map" in line.start(from_the_map=True).warnings[0]
    line.service.trials.cancel(LINE, line.trial_id)
    case = CaseChange(question="What does a rider change?", reference="The contract")
    line.service.lines.add_case(LINE, line.terms["rider"], TEST_SET, case)
    warning = line.start().warnings[0]
    assert warning.startswith("1 of 201 open test cases") and "favours the map" in warning


def test_a_test_that_never_speaks_of_the_thin_terms_gives_a_warning(line: Compared) -> None:
    line.evaluation.texts = (("Who opens the office?", "The caretaker"),)
    assert "can hardly show" in line.start().warnings[0]


def test_a_comparison_says_what_is_missing_for_it(
    service: CurationService, add: AddDocument
) -> None:
    line = ALine(service, add)

    def problem() -> str:
        with pytest.raises(ConflictError) as refused:
            line.service.trials.start(LINE)
        return refused.value.detail

    assert "no finished training" in problem()
    line.trained(line.dataset(*line.pairs(*OTHER[:6], RIDER[0])))
    assert "Nobody has counted" in problem()
    line.count()
    line.service.concept_map.add_term(PROJECT, "caretaker")
    assert "has changed since" in problem()
    line.count()
    kept = line.evaluation.test_sets
    line.evaluation.test_sets = {}
    assert "no test set" in problem()
    line.evaluation.test_sets = kept
    line.service.lines.save_settings(LINE, LineSettings(fewest_pairs=1))
    for it in line.service.lines.view(LINE).terms:
        line.service.lines.mark(LINE, it.term.id, needed=False)
    assert "would change nothing" in problem()


def test_the_same_passages_on_both_sides_end_it_before_anybody_pays(line: Compared) -> None:
    for name in ("office", "rider"):
        line.service.lines.mark(LINE, line.terms[name], needed=False)
    others = [it for it in line.chunks if not any(text in line.chunks[it].text for text in EXCESS)]
    version = line.service.lines.view(LINE).version
    assert version is not None
    first, *more = line.datasets.rows[version.id]
    cited = tuple(
        Citation(
            chunk_id=chunk.id,
            chunk_digest="",
            document_id=chunk.document_id,
            document_name=chunk.document_name,
            document_version=chunk.document_version,
            document_digest="",
            folder="",
        )
        for chunk in (line.chunks[it] for it in others)
    )
    line.datasets.rows[version.id] = [replace(first, citations=cited), *more]
    trial = line.start()
    assert trial.state == MapTrialState.FAILED and "the same passages" in (trial.reason or "")
    assert "dataset_version_id" not in trial.sides[MapSide.WITH]


def test_no_free_passage_about_a_thin_term_ends_it(line: Compared) -> None:
    for name in ("excess", "rider"):
        line.service.lines.mark(LINE, line.terms[name], needed=False)
    caretaker = line.service.concept_map.add_term(line.line.project_id, "caretaker")
    line.count()
    trial = line.start()
    assert trial.term_ids == [caretaker] and trial.state == MapTrialState.FAILED
    assert "No passage" in (trial.reason or "")
    assert len(line.training.list_runs(LINE)) == 1 and not line.evaluation.runs
