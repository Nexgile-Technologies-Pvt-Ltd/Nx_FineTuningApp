"""Routes for what the concept map does for a model line, below `/api/v1/curation/map`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetVersion
from nx_engine.contracts.evaluation import CaseChange, Difference
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .answers import Conflict, question_and_answer
from .api_shared import CurationRun, run_info, service
from .coverage import MOST_WANTED, LineSettings, MapGap, TermCount, Wanted
from .models import MapTrialRow
from .runs import RunKind
from .trials import (
    MOST_PASSAGES,
    PASSAGES,
    STEPS,
    MapDecision,
    MapSide,
    MapTrialState,
    MapTrialStep,
    MapVerdict,
)

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]
LongText = Annotated[str, Field(min_length=1, max_length=20_000)]


def _needs(right: str, *actions: str) -> dict[str, Any]:
    return {"x-right": right} | ({"x-audit": list(actions)} if actions else {})


# What goes over the wire


class MapLineSettings(ContractModel):
    fewest_pairs: int = Field(ge=1, le=MOST_WANTED)
    """With fewer pairs, a term counts as thin."""
    fewest_cases: int = Field(ge=0, le=MOST_WANTED)
    """The same for test cases."""
    model_id: str | None = None
    """The model on this computer that compares the answers."""


class MapDataset(ContractModel):
    id: str
    name: str
    number: int


class MapLine(ContractModel):
    """The switch of a model line, and the newest numbers."""

    line_id: str
    line_name: str
    project_id: str
    uses_map: bool
    reason: str
    """Why the map is on or off."""
    changed_by: str | None
    changed_at: UtcDatetime | None
    settings: MapLineSettings
    dataset: MapDataset | None
    """The version that a count looks at now."""
    chosen_dataset_id: str | None
    """None: always the newest one."""
    datasets: list[MapDataset]
    pairs: int
    cases: int
    blind_cases: int
    """They are in no number of a term, because that would say what they ask."""
    counted_at: UtcDatetime | None
    compared_at: UtcDatetime | None
    is_old: bool
    """The dataset or the map has changed since the last count."""
    terms: int
    thin_terms: int
    conflicts: int
    run: CurationRun | None


class MapLineTerm(ContractModel):
    term_id: str
    name: str
    definition: str
    pairs: int
    cases: int
    chunks: int | None
    """In how many chunks of the documents it stands. None: nobody has looked yet."""
    conflicts: int
    not_needed: bool
    gaps: list[MapGap]
    chunk_ids: list[str]


class MapLineCount(ContractModel):
    dataset_version_id: str | None = None
    """None: the newest one, now and later."""
    compare_answers: bool = False
    """Also let a model look for answers that contradict each other."""


class MapTermNeed(ContractModel):
    needed: bool


class MapAnswer(ContractModel):
    row_id: str
    question: str
    answer: str
    documents: list[str]


class MapConflict(ContractModel):
    id: str
    term_id: str
    term: str
    dataset_version_id: str
    first: MapAnswer | None
    """None when the row has changed since."""
    second: MapAnswer | None


class MapTrialPlan(ContractModel):
    """What a comparison would do now."""

    run_id: str | None
    run_name: str | None
    dataset: MapDataset | None
    test_set_id: str | None
    test_set_name: str | None
    test_cases: int
    thin_terms: int
    problem: str | None
    next_step: str | None


class MapTrialStart(ContractModel):
    passages: int = Field(default=PASSAGES, ge=1, le=MOST_PASSAGES)
    """Passages that each side gets new pairs from."""
    test_set_from_map: bool = False
    """Somebody made the test set with the help of the map."""


class MapTrialSide(ContractModel):
    side: MapSide
    passage_count: int
    dataset_version_id: str | None
    run_id: str | None
    version_id: str | None
    version_name: str | None
    test_id: str | None
    passed: int | None
    cases: int | None
    rate: float | None
    low: float | None
    high: float | None


class MapDifference(ContractModel):
    """The run with the map against the one without it, on the same cases."""

    name: str | None
    """The category of test cases. None: all of them."""
    difference: Difference
    cases: int
    fixed: int
    broken: int
    change: float | None
    low: float | None
    high: float | None
    detail: str


class MapTrial(ContractModel):
    id: str
    state: MapTrialState
    step: MapTrialStep
    steps: list[MapTrialStep]
    reason: str | None
    next_step: str | None
    screen_path: str | None
    warnings: list[str]
    sides: list[MapTrialSide]
    verdict: MapVerdict | None
    differences: list[MapDifference]
    decision: MapDecision | None
    decided_by: str | None
    decided_at: UtcDatetime | None
    started_by: str
    started_at: UtcDatetime
    ended_at: UtcDatetime | None


class MapTrialStarted(ContractModel):
    id: str


class MapSwitch(ContractModel):
    on: bool


class NewMapCase(ContractModel):
    term_id: Id
    test_set_id: Id
    question: LongText
    reference: LongText


class MapPairsStart(ContractModel):
    passages: int = Field(default=PASSAGES, ge=1, le=MOST_PASSAGES)


class MapPairsStarted(ContractModel):
    dataset_version_id: str


# The line


@router.get("/lines", openapi_extra=_needs("look"))
def list_map_lines(project_id: ProjectId) -> list[MapLine]:
    """Every model line of a project, and whether it uses the map."""
    return [_line(it.id) for it in registry.get(Projects).list_lines(project_id)]


@router.get("/lines/{line_id}", openapi_extra=_needs("look"))
def get_map_line(line_id: Id) -> MapLine:
    """Return what the concept map says about a model line: the settings, the counts, and whether the map is on."""
    return _line(line_id)


@router.put(
    "/lines/{line_id}/settings",
    status_code=204,
    openapi_extra=_needs("build", "curation.map_line_settings_changed"),
)
def save_map_line_settings(line_id: Id, body: MapLineSettings) -> None:
    """Say how many pairs and test cases a term should have, and which model writes and compares."""
    here = service()
    project_id = here.lines.row(line_id).project_id
    if body.model_id is not None:
        here.classification.check_model(project_id, body.model_id)
    here.lines.save_settings(
        line_id, LineSettings(body.fewest_pairs, body.fewest_cases, body.model_id)
    )


@router.post(
    "/lines/{line_id}/counts",
    status_code=202,
    openapi_extra=_needs("build", "curation.map_answers_compared"),
)
def count_for_map_line(line_id: Id, body: MapLineCount) -> CurationRun:
    """Count the pairs and test cases of each term, and compare the answers when that is wanted."""
    here = service()
    if body.compare_answers:
        here.answers.check(line_id)
    wanted = [Wanted.COUNT, *([Wanted.ANSWERS] if body.compare_answers else [])]
    return run_info(here.runs.get(here.lines.want(line_id, wanted, body.dataset_version_id)))


@router.get("/lines/{line_id}/terms", openapi_extra=_needs("read_content"))
def list_map_line_terms(
    line_id: Id,
    page: PageQuery,
    gap: MapGap | None = None,
    contains: str | None = None,
    not_needed: bool = False,
) -> Page[MapLineTerm]:
    """The confirmed terms, those with the fewest pairs and test cases first."""
    wanted = " ".join((contains or "").casefold().split())
    found = [
        it
        for it in service().lines.view(line_id).terms
        if it.not_needed == not_needed
        and (gap is None or gap in it.gaps)
        and wanted in it.term.label.casefold()
    ]
    start = int(page.cursor) if page.cursor and page.cursor.isdecimal() else 0
    end = start + page.limit
    return Page(
        items=[_term(it) for it in found[start:end]],
        next_cursor=str(end) if end < len(found) else None,
    )


@router.put(
    "/lines/{line_id}/terms/{term_id}",
    status_code=204,
    openapi_extra=_needs("review", "curation.map_term_marked"),
)
def mark_map_line_term(line_id: Id, term_id: Id, body: MapTermNeed) -> None:
    """Say that a term is needed for this line or not. One that is not needed is no gap."""
    service().lines.mark(line_id, term_id, needed=body.needed)


@router.post(
    "/lines/{line_id}/cases",
    status_code=204,
    openapi_extra=_needs("build", "curation.map_case_added"),
)
def add_map_case(line_id: Id, body: NewMapCase) -> None:
    """Add a test case for a term. The app remembers that the map asked for it, because a comparison
    has to say so."""
    change = CaseChange(question=body.question, reference=body.reference)
    service().lines.add_case(line_id, body.term_id, body.test_set_id, change)


@router.post(
    "/lines/{line_id}/pairs",
    status_code=202,
    openapi_extra=_needs("build", "curation.map_pairs_started"),
)
def write_map_pairs(line_id: Id, body: MapPairsStart) -> MapPairsStarted:
    """Let a teacher write pairs for the thin terms into a draft. Only where the map is on."""
    return MapPairsStarted(dataset_version_id=service().trials.write_pairs(line_id, body.passages))


# Answers that contradict each other


@router.get("/lines/{line_id}/conflicts", openapi_extra=_needs("read_content"))
def list_map_conflicts(line_id: Id, page: PageQuery) -> Page[MapConflict]:
    """List the answers of the dataset that contradict each other, as the model has found them."""
    found = service().answers.page(line_id, page)
    return Page(items=[_conflict(it) for it in found.items], next_cursor=found.next_cursor)


@router.post(
    "/lines/{line_id}/conflicts/{conflict_id}/both-right",
    status_code=204,
    openapi_extra=_needs("review", "curation.map_conflict_decided"),
)
def keep_both_answers(line_id: Id, conflict_id: Id) -> None:
    """Both answers are right. The app does not show these two again."""
    service().answers.both_right(line_id, conflict_id)


# Does the map help?


@router.get("/lines/{line_id}/trial-plan", openapi_extra=_needs("look"))
def plan_map_trial(line_id: Id) -> MapTrialPlan:
    """Say what a comparison with and without the map would train and test, or why it cannot start."""
    plan = service().trials.plan(line_id)
    return MapTrialPlan(
        run_id=plan.run.id if plan.run else None,
        run_name=plan.run.spec.name if plan.run else None,
        dataset=_dataset(plan.version),
        test_set_id=plan.test_set.id if plan.test_set else None,
        test_set_name=plan.test_set.name if plan.test_set else None,
        test_cases=plan.test_set.open_cases if plan.test_set else 0,
        thin_terms=plan.thin_terms,
        problem=plan.problem,
        next_step=plan.next_step,
    )


@router.get("/lines/{line_id}/trials", openapi_extra=_needs("look"))
def list_map_trials(line_id: Id) -> list[MapTrial]:
    """The comparisons of a model line, the newest first."""
    return [_trial(it) for it in service().trials.of_line(line_id)]


@router.post(
    "/lines/{line_id}/trials",
    status_code=202,
    openapi_extra=_needs("build", "curation.map_trial_started", "curation.map_trial_ended"),
)
def start_map_trial(line_id: Id, body: MapTrialStart) -> MapTrialStarted:
    """Train one model with the map and one without it, and test both. The switch follows the result."""
    return MapTrialStarted(
        id=service().trials.start(
            line_id, passages=body.passages, from_the_map=body.test_set_from_map
        )
    )


@router.post(
    "/lines/{line_id}/trials/{trial_id}/cancel",
    status_code=204,
    openapi_extra=_needs("build", "curation.map_trial_ended"),
)
def cancel_map_trial(line_id: Id, trial_id: Id) -> None:
    """Stop a comparison. The runs and versions that it has made stay."""
    service().trials.cancel(line_id, trial_id)


@router.put(
    "/lines/{line_id}/switch",
    status_code=204,
    openapi_extra=_needs("build", "curation.map_switched"),
)
def switch_map(line_id: Id, body: MapSwitch) -> None:
    """Off is always possible. On needs a comparison that speaks for the map."""
    service().trials.switch(line_id, on=body.on)


# From rows to answers


def _line(line_id: str) -> MapLine:
    here = service()
    seen = here.lines.view(line_id)
    row = seen.line
    run = here.runs.latest(RunKind.MAP_LINES, row.project_id)
    versions = registry.get(Datasets).list_versions(line_id=line_id)
    return MapLine(
        line_id=line_id,
        line_name=registry.get(Projects).get_line(line_id).name,
        project_id=row.project_id,
        uses_map=row.uses_map,
        reason=row.reason,
        changed_by=row.changed_by,
        changed_at=row.changed_at,
        settings=MapLineSettings(
            fewest_pairs=row.fewest_pairs, fewest_cases=row.fewest_cases, model_id=row.model_id
        ),
        dataset=_dataset(seen.version),
        chosen_dataset_id=row.dataset_version_id,
        datasets=[found for it in versions if (found := _dataset(it)) is not None],
        pairs=row.totals.get("pairs", 0),
        cases=row.totals.get("cases", 0),
        blind_cases=row.totals.get("blind_cases", 0),
        counted_at=row.counted_at,
        compared_at=row.compared_at,
        is_old=seen.is_old,
        terms=len(seen.terms),
        thin_terms=sum(bool(it.gaps) for it in seen.terms),
        conflicts=sum(it.conflicts for it in seen.terms),
        run=None if run is None else run_info(run),
    )


def _dataset(version: DatasetVersion | None) -> MapDataset | None:
    if version is None:
        return None
    return MapDataset(id=version.id, name=version.dataset_name, number=version.number)


def _term(it: TermCount) -> MapLineTerm:
    return MapLineTerm(
        term_id=it.term.id,
        name=it.term.label,
        definition=it.term.definition,
        pairs=it.pairs,
        cases=it.cases,
        chunks=it.chunks,
        conflicts=it.conflicts,
        not_needed=it.not_needed,
        gaps=list(it.gaps),
        chunk_ids=list(it.term.chunk_ids),
    )


def _conflict(it: Conflict) -> MapConflict:
    return MapConflict(
        id=it.row.id,
        term_id=it.row.term_id,
        term=it.term,
        dataset_version_id=it.row.dataset_version_id,
        first=_answer(it.first),
        second=_answer(it.second),
    )


def _answer(row: DatasetRow | None) -> MapAnswer | None:
    if row is None:
        return None
    question, answer = question_and_answer(row)
    return MapAnswer(
        row_id=row.row_id,
        question=question,
        answer=answer,
        documents=list(dict.fromkeys(it.document_name for it in row.citations)),
    )


def _trial(row: MapTrialRow) -> MapTrial:
    result = row.result or {}
    differences = []
    if result:
        every: list[tuple[str | None, Mapping[str, Any]]] = [
            (None, result["overall"]),
            *result["slices"].items(),
        ]
        differences = [
            MapDifference(
                name=name,
                difference=it["difference"],
                cases=it["cases"],
                fixed=it["fixed"],
                broken=it["broken"],
                change=it["change"],
                low=(it["interval"] or {}).get("low"),
                high=(it["interval"] or {}).get("high"),
                detail=it["detail"],
            )
            for name, it in every
        ]
    return MapTrial(
        id=row.id,
        state=MapTrialState(row.state),
        step=MapTrialStep(row.step),
        steps=list(STEPS),
        reason=row.reason,
        next_step=row.next_step,
        screen_path=row.screen_path,
        warnings=row.warnings,
        sides=[_side(row, it, (result.get("scores") or {}).get(it) or {}) for it in MapSide],
        verdict=result.get("verdict"),
        differences=differences,
        decision=None if row.decision is None else MapDecision(row.decision),
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        started_by=str(row.started_by.get("name", "")),
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


def _side(row: MapTrialRow, side: MapSide, score: Mapping[str, Any]) -> MapTrialSide:
    made = row.sides.get(side, {})
    interval = score.get("interval") or {}
    return MapTrialSide(
        side=side,
        passage_count=len(row.passages.get(side, ())),
        dataset_version_id=made.get("dataset_version_id"),
        run_id=made.get("run_id"),
        version_id=made.get("version_id"),
        version_name=made.get("version_name"),
        test_id=made.get("test_id"),
        passed=score.get("passed"),
        cases=score.get("cases"),
        rate=score.get("rate"),
        low=interval.get("low"),
        high=interval.get("high"),
    )
