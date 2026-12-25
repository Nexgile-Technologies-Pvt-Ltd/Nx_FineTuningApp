"""Failures and their themes (TRC-7). ALL DATA IS MADE UP."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from nx_engine.contracts.llm import EmbedResult, ModelNotAvailableError
from nx_engine.contracts.traces import Opinion, TraceFilter
from nx_engine.fakes.llm import SAMPLE_EMBEDDING_ID
from nx_engine.modules.traces.failures import LEAST, Failure, FailureReason, GraderDoubt
from nx_engine.modules.traces.models import (
    GradeRow,
    GroupingRow,
    ThemeCaseRow,
    ThemeRow,
    TraceRow,
    VectorRow,
)
from nx_engine.modules.traces.tests.contract_checks import (
    AGENT,
    MINUTE,
    PROJECT,
    START,
    request,
    take,
)
from nx_engine.modules.traces.tests.planted import PlantedLlm, landed_right, planted
from nx_engine.modules.traces.tests.standins import World
from nx_engine.modules.traces.themes import Theme, ThemeNotSplitError, ThemePlan
from nx_engine.modules.traces.theming import ThemeKind, TooFewFailuresError
from nx_engine.modules.traces.work import TraceWorkState

HERE = TraceFilter(project_id=PROJECT)


@pytest.fixture
def world() -> World:
    world = World.with_agents()
    world.llm = PlantedLlm()
    return world


def fail(world: World, questions: Sequence[str], *, first: int = 0) -> list[str]:
    """Stores one trace for each question, and somebody finds its answer bad."""
    ids = [store(world, question, first + n) for n, question in enumerate(questions)]
    rate(world, ids, Opinion.BAD)
    return ids


def store(world: World, question: str, at: int, **values: Any) -> str:
    moment = START - timedelta(days=1) + at * MINUTE
    said = request(f"request-{at}", question, conversation_digest=f"talk-{at}", at=moment)
    take(world.traces, replace(said, **values))
    with world.database.read_session() as session:
        return session.scalars(select(TraceRow.id).where(TraceRow.at == moment)).one()


def rate(world: World, trace_ids: Sequence[str], opinion: Opinion | None) -> None:
    with world.database.session() as session:
        session.execute(update(TraceRow).where(TraceRow.id.in_(trace_ids)).values(opinion=opinion))


def group(world: World, where: TraceFilter = HERE) -> tuple[GroupingRow, list[Theme]]:
    row = world.traces.theming.start(PROJECT, where)
    world.work()
    return world.traces.theming.row(row.id), world.traces.themes.of(row.id)


def cases(world: World, theme: Theme, limit: int = 7) -> list[Failure]:
    found: list[Failure] = []
    cursor = None
    while True:
        items, cursor = world.traces.themes.cases(theme.row.id, cursor=cursor, limit=limit)
        found += items
        if cursor is None:
            return found


# What a failure is


def test_what_counts_as_a_failure(world: World) -> None:
    fine = store(world, "Fine", 0)
    bad = store(world, "Bad", 1)
    mixed = store(world, "Mixed", 2)
    cut = store(world, "Cut", 3, is_whole=False)
    cut_and_good = store(world, "Cut, and it was enough", 4, is_whole=False)
    silent = store(world, "Silent", 5, answer=None, error_code="router.no_model")
    graded = [store(world, f"Graded {n}", 6 + n) for n in range(5)]
    rate(world, [bad], Opinion.BAD)
    rate(world, [mixed], Opinion.MIXED)
    rate(world, [cut_and_good, graded[1]], Opinion.GOOD)
    with world.database.session() as session:
        for trace_id, is_good, doubt in (
            (fine, True, None),
            (bad, False, None),
            (graded[0], False, None),
            (graded[1], False, None),
            (graded[2], False, GraderDoubt.WAITING),
            (graded[3], False, GraderDoubt.GRADER_WRONG),
            (graded[4], False, GraderDoubt.GRADER_RIGHT),
        ):
            session.add(
                GradeRow(
                    trace_id=trace_id,
                    project_id=PROJECT,
                    grader="judge-1",
                    grader_name="A made-up judge",
                    is_good=is_good,
                    at=START,
                    doubt=doubt,
                )
            )
    found, more = world.traces.failures.page(HERE, limit=50)
    assert more is None
    assert [(it.trace.id, it.reasons) for it in found] == [
        (graded[4], (FailureReason.GRADED_BAD,)),
        (graded[2], (FailureReason.GRADED_BAD,)),
        (graded[0], (FailureReason.GRADED_BAD,)),
        (silent, (FailureReason.NO_ANSWER,)),
        (cut, (FailureReason.CUT_OFF,)),
        (bad, (FailureReason.RATED_BAD, FailureReason.GRADED_BAD)),
    ]
    numbers = world.traces.failures.numbers(HERE)
    assert (numbers.total, numbers.can_group) == (6, False)
    assert numbers.by_reason == {
        FailureReason.RATED_BAD: 1,
        FailureReason.GRADED_BAD: 4,
        FailureReason.CUT_OFF: 1,
        FailureReason.NO_ANSWER: 1,
    }
    some, more = world.traces.failures.page(HERE, FailureReason.GRADED_BAD, limit=3)
    rest, end = world.traces.failures.page(HERE, FailureReason.GRADED_BAD, cursor=more, limit=3)
    assert [it.trace.id for it in (*some, *rest)] == [graded[4], graded[2], graded[0], bad]
    assert end is None


def test_with_too_few_failures_there_is_only_the_list(world: World) -> None:
    fail(world, [f"Question {n}" for n in range(LEAST - 1)])
    with pytest.raises(TooFewFailuresError, match="There are 29 failures") as error:
        world.traces.theming.start(PROJECT, HERE)
    assert "list" in error.value.next_step
    assert (world.traces.theming.rows(PROJECT), world.jobs.titles) == ([], [])
    assert len(world.traces.failures.page(HERE, limit=50)[0]) == LEAST - 1


# The themes


def test_every_theme_opens_all_of_its_cases_and_the_rest_is_other(world: World) -> None:
    rows = planted("insurance")
    ids = fail(world, [row.question for row in rows])
    grouping, themes = group(world)
    assert (grouping.state, grouping.done, grouping.total) == (TraceWorkState.DONE, 110, 110)
    assert grouping.model == f"{SAMPLE_EMBEDDING_ID}@1"
    *named, other = themes
    assert (other.row.kind, len(named)) == (ThemeKind.OTHER, 6)
    opened = {it.row.id: cases(world, it) for it in themes}
    for theme in themes:
        assert theme.size == theme.row.size == len(opened[theme.row.id])
        assert [it.trace.id for it in theme.examples] == [
            it.trace.id for it in opened[theme.row.id][:3]
        ]
        assert world.traces.themes.trace_ids(theme.row.id, 4) == [
            it.trace.id for it in opened[theme.row.id][:4]
        ]
    everybody = [it.trace.id for found in opened.values() for it in found]
    assert sorted(everybody) == sorted(ids), "each failure is in one theme"
    *members, others = [[ids.index(c.trace.id) for c in opened[it.row.id]] for it in themes]
    assert landed_right(rows, members, others) == 105, "as in docs/decisions/E09.4.md"
    assert all(it.row.words for it in named)
    sizes = [it.size for it in named]
    assert sizes == sorted(sizes, reverse=True)
    assert world.actions()[-2:] == ["traces.grouping_started", "traces.grouping_ended"]


def test_the_same_cases_give_the_same_themes(world: World) -> None:
    fail(world, [row.question for row in planted("insurance")])
    seen = []
    for _ in range(2):
        _, themes = group(world)
        seen.append(
            [(it.row.kind, it.row.words, [c.trace.id for c in cases(world, it)]) for it in themes]
        )
    assert seen[0] == seen[1]
    assert len(world.llm.embedded) == 110, "the vectors were kept"


def test_answers_that_never_came_have_their_own_themes(world: World) -> None:
    for n in range(20):
        code = "router.no_model" if n < 13 else None
        store(world, f"Question {n}", n, answer=None, error_code=code)
    fail(world, [row.question for row in planted("shop")][:20], first=20)
    grouping, themes = group(world)
    assert [(it.row.kind, it.row.error_code, it.size) for it in themes] == [
        (ThemeKind.ERROR, "router.no_model", 13),
        (ThemeKind.ERROR, None, 7),
        (ThemeKind.OTHER, None, 20),
    ], "twenty questions are too few to compare"
    assert (grouping.model, world.llm.embedded) == (None, [])
    assert {it.reasons for it in cases(world, themes[0])} == {(FailureReason.NO_ANSWER,)}


def test_a_question_without_a_text_fits_nowhere(world: World) -> None:
    rows = planted("shop")
    fail(world, [row.question for row in rows])
    picture = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    body = {"model": "nx", "messages": [{"role": "user", "content": picture}]}
    only_a_picture = store(world, "", 100, request=body)
    rate(world, [only_a_picture], Opinion.BAD)
    _, themes = group(world)
    assert only_a_picture in {it.trace.id for it in cases(world, themes[-1])}
    assert themes[-1].row.kind == ThemeKind.OTHER


def test_without_a_model_the_work_says_what_to_do(world: World) -> None:
    fail(world, [row.question for row in planted("shop")])

    def embed(texts: Sequence[str], **_: Any) -> EmbedResult:
        raise ModelNotAvailableError("No embedding model is here.", "Download one.")

    world.llm.embed = embed  # type: ignore[method-assign]
    grouping, themes = group(world)
    assert (grouping.state, grouping.problem, grouping.next_step, themes) == (
        TraceWorkState.FAILED,
        "No embedding model is here.",
        "Download one.",
        [],
    )


def test_vectors_of_another_model_are_made_again(world: World) -> None:
    rows = planted("shop")
    fail(world, [row.question for row in rows[:35]])
    first, _ = group(world)
    world.llm.version = "2"  # type: ignore[attr-defined]
    fail(world, [row.question for row in rows[35:]], first=50)
    second, _ = group(world)
    assert (first.model, second.model) == tuple(f"{SAMPLE_EMBEDDING_ID}@{n}" for n in "12")
    assert len(world.llm.embedded) == 35 + 10 + 35
    with world.database.read_session() as session:
        assert set(session.scalars(select(VectorRow.model))) == {second.model}


def test_a_stop_and_a_start_again(world: World) -> None:
    fail(world, [row.question for row in planted("insurance")])
    row = world.traces.theming.start(PROJECT, HERE)
    usual = world.llm.embed

    def embed(texts: Sequence[str], **options: Any) -> EmbedResult:
        if world.llm.embedded:
            world.traces.theming.halt(row.id)
        return usual(texts, **options)

    world.llm.embed = embed  # type: ignore[method-assign]
    world.traces.theming.begin(row.id)
    while not world.traces.theming.how_far(row.id).is_over:
        pass
    assert world.traces.theming.row(row.id).state == TraceWorkState.RUNNING
    assert world.traces.themes.of(row.id) == []
    world.llm.embed = usual  # type: ignore[method-assign]
    world.work()
    assert world.traces.theming.row(row.id).state == TraceWorkState.DONE
    assert len(world.llm.embedded) == 110
    assert len(world.traces.themes.of(row.id)) == 7


def test_deleted_traces_leave_nothing_behind(world: World) -> None:
    ids = fail(world, [row.question for row in planted("shop")])
    _, themes = group(world)
    first = cases(world, themes[0])[0].trace.id
    world.traces.delete_trace(first)
    again = world.traces.themes.one(themes[0].row.id)
    assert (again.size, again.row.size) == (themes[0].size - 1, themes[0].size)
    assert len(cases(world, again)) == again.size
    with world.database.read_session() as session:
        for table in (VectorRow, ThemeCaseRow):
            assert session.scalar(select(func.count()).select_from(table)) == len(ids) - 1
    world.traces.of_a_project.delete_project(PROJECT)
    with world.database.read_session() as session:
        for its in (VectorRow, ThemeCaseRow, ThemeRow, GroupingRow):
            assert session.scalar(select(func.count()).select_from(its)) == 0


def test_a_filter_chooses_the_failures(world: World) -> None:
    fail(world, [row.question for row in planted("shop")])
    nobody = TraceFilter(project_id=PROJECT, agent_id="another-agent")
    with pytest.raises(TooFewFailuresError, match="There are 0"):
        world.traces.theming.start(PROJECT, nobody)
    grouping, _ = group(world, TraceFilter(project_id=PROJECT, agent_id=AGENT))
    assert grouping.wanted == {"agent_id": AGENT}
    with pytest.raises(TooFewFailuresError, match="There are 0"):
        world.traces.theming.start("another-project", TraceFilter())


# What the owner does


def test_a_theme_with_nearly_everything_can_be_split(world: World) -> None:
    fail(world, [row.question for row in planted("shop")])
    _, themes = group(world)
    large = themes[0]
    assert (large.size, large.can_split) == (41, True)
    world.traces.themes.split(large.row.id)
    split = world.traces.themes.one(large.row.id)
    *parts, rest = split.parts
    assert len(parts) >= 2 and rest.row.kind == ThemeKind.OTHER
    assert not split.can_split
    inside = [it.trace.id for part in split.parts for it in cases(world, part)]
    assert sorted(inside) == sorted(it.trace.id for it in cases(world, split))
    world.traces.themes.split(large.row.id)
    assert [it.row.id for it in world.traces.themes.one(large.row.id).parts] == [
        it.row.id for it in split.parts
    ], "a second click changes nothing"
    world.traces.themes.join(large.row.id)
    joined = world.traces.themes.one(large.row.id)
    assert (joined.parts, joined.can_split, joined.size) == ([], True, 41)
    with pytest.raises(ThemeNotSplitError, match="no clear parts"):
        world.traces.themes.split(themes[-1].row.id)
    assert world.actions()[-2:] == ["traces.theme_split", "traces.theme_joined"]


def test_the_owner_names_a_theme_and_says_what_to_do(world: World) -> None:
    fail(world, [row.question for row in planted("shop")])
    _, themes = group(world)
    theme_id = themes[0].row.id
    world.traces.themes.rename(theme_id, "  Parcels that\ncome late ")
    world.traces.themes.plan(theme_id, ThemePlan.DATA, " Ask for 200 answers. ")
    row = world.traces.themes.one(theme_id).row
    assert (row.name, row.plan, row.note) == (
        "Parcels that come late",
        "data",
        "Ask for 200 answers.",
    )
    assert row.planned_by and row.planned_at == world.time
    world.traces.themes.rename(theme_id, " ")
    world.traces.themes.plan(theme_id, None)
    row = world.traces.themes.one(theme_id).row
    assert (row.name, row.plan, row.note) == (None, None, None)
