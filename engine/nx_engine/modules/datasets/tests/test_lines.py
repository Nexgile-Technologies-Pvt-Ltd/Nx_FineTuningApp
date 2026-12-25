"""What the page of a model line shows about its datasets, and what goes away with the line."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from nx_engine.contracts.datasets import (
    TOPIC_RUN_ENDED,
    TOPIC_VERSION_CHANGED,
    OverlapCause,
    TestCase,
    VersionNotFoundError,
)
from nx_engine.contracts.projects import (
    LineAction,
    LineParticipant,
    Outcome,
    ProjectParticipant,
    RowScope,
    Stage,
    StageState,
    StepParticipant,
)
from nx_engine.contracts.training import RunNotFoundError
from nx_engine.core import events
from nx_engine.modules.datasets.lines import DatasetsOfALine
from nx_engine.modules.datasets.models import MemberRecord, RowRecord, RunRecord, TestCaseRecord
from nx_engine.modules.datasets.review import NewDecision, ReviewDecision
from nx_engine.modules.datasets.service import LeftOutReason
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, cite, fill, passage
from sqlalchemy import func, select, update

OTHER_LINE = "01900000-0000-7000-8000-000000000012"
SCOPE = RowScope(project_id=PROJECT, line_id=LINE)


@pytest.fixture
def lines(world: World) -> DatasetsOfALine:
    """`training` knows two runs: one of this line, and one of another line."""
    known = {"mine": LINE, "other": OTHER_LINE}

    def get_run(run_id: str) -> Any:
        if run_id not in known:
            raise RunNotFoundError("There is no such run.")
        return SimpleNamespace(line_id=known[run_id])

    training = cast(Any, SimpleNamespace(get_run=get_run))
    return DatasetsOfALine(world.service, training=lambda: training, models=lambda: training)


def draft(world: World, *rows: Any, line: str | None = LINE, name: str = "Sample") -> str:
    version = world.service.create_draft(project_id=PROJECT, name=name, line_id=line).id
    if rows:
        world.service.add_rows(version, rows)
    return version


def count(world: World, table: Any) -> int:
    with world.service.reading() as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


def test_it_is_all_that_projects_asks_for(lines: DatasetsOfALine) -> None:
    for wanted in (LineParticipant, ProjectParticipant, StepParticipant):
        assert isinstance(lines, wanted)


def test_the_stage_says_what_to_do_next(world: World, lines: DatasetsOfALine) -> None:
    def status() -> Any:
        return lines.stage_status(LINE, Stage.BUILD_DATASET)

    assert (status().state, status().changed_at) == (StageState.NOT_STARTED, None)

    version = draft(world, chat(citations=(passage("a", "1"),)))
    found = status()
    assert found.state is StageState.NEEDS_ATTENTION
    assert "1 row was not checked" in found.reason
    assert found.screen_path == f"/datasets/versions/{version}"

    run = world.service.support.start(version, SupportSettings())
    world.service.runs.wait(run.id)
    assert "still a draft" in status().reason

    with world.session() as session:
        session.execute(update(RunRecord).values(state="running"))
    found = status()
    assert found.state is StageState.RUNNING
    assert [r.run_id for r in found.active_runs] == [run.id]
    (blocker,) = lines.blockers(LINE, LineAction.DELETE)
    assert "Checking answers for “Sample” version 1" in blocker.reason
    assert lines.project_blockers(PROJECT, LineAction.DELETE) == []
    with world.session() as session:
        session.execute(update(RunRecord).values(state="succeeded"))

    frozen = world.freeze(version)
    world.service.create_draft(project_id=PROJECT, parent_version_id=version)
    found = status()
    assert (found.state, found.changed_at) == (StageState.DONE, frozen.frozen_at)
    assert found.reason == "“Sample” version 1 has 1 rows."
    assert lines.blockers(LINE, LineAction.DELETE) == []


def test_the_run_log_of_the_line_has_each_run_and_each_frozen_version(world: World) -> None:
    version = draft(world, chat(citations=(passage("a", "1"),)))
    alone = draft(world, chat(citations=(passage("a", "1"),)), line=None, name="Without a line")
    for one in (version, alone):
        world.freeze(one)
    entries = [(e.event.summary, e.event.outcome, e.event.run_id) for e in world.projects.entries]
    run = world.service.runs.of_version(version)[0].id
    assert entries == [
        ("Checking answers: “Sample” version 1", Outcome.STARTED, run),
        ("Checking answers: “Sample” version 1", Outcome.SUCCEEDED, run),
        ("Dataset frozen: “Sample” version 1", Outcome.SUCCEEDED, None),
    ]


def test_an_import_is_in_the_run_log(world: World) -> None:
    done = world.read_file(draft(world), '{"question": "How long?", "answer": "Ten days."}\n')
    assert done.added == 1
    entries = [(e.event.outcome, e.event.run_id, e.event.job_id) for e in world.projects.entries]
    assert entries == [
        (Outcome.STARTED, done.id, done.job_id),
        (Outcome.SUCCEEDED, done.id, done.job_id),
    ]


def test_others_hear_about_versions_and_runs(world: World) -> None:
    heard: list[tuple[str, Any]] = []
    stop = events.subscribe(
        [TOPIC_VERSION_CHANGED, TOPIC_RUN_ENDED],
        lambda some: heard.extend((e.topic, e.data) for e in some),
    )
    version = draft(world, chat(citations=(passage("a", "1"),)))
    world.freeze(version)
    world.service.delete_version(version)
    until = time.monotonic() + 5
    while len(heard) < 4 and time.monotonic() < until:
        time.sleep(0.02)
    stop()
    run = world.service.runs
    assert run is not None
    assert [(topic, data.get("action") or data.get("state")) for topic, data in heard] == [
        (TOPIC_VERSION_CHANGED, "created"),
        (TOPIC_RUN_ENDED, "succeeded"),
        (TOPIC_VERSION_CHANGED, "frozen"),
        (TOPIC_VERSION_CHANGED, "deleted"),
    ]
    assert {data["version_id"] for _, data in heard} == {version}


# Delete


def test_a_line_takes_its_versions_with_it_except_those_that_another_line_uses(
    world: World, lines: DatasetsOfALine
) -> None:
    mine, shared, unused = (draft(world, chat(f"{n}?"), name=n) for n in ("Mine", "Two", "No"))
    outside = draft(world, chat("Outside?"), line=None, name="Outside")
    for version in (mine, shared):
        world.service.freeze(version)
    use = world.service.record_use
    use(mine, user_kind="run", user_id="mine", user_name="Run 1")
    use(mine, user_kind="run", user_id="deleted before", user_name="Run 2")
    use(shared, user_kind="run", user_id="other", user_name="Run 3")
    world.service.check_overlap(LINE, [TestCase(case_id="1", question="Q?")], test_set_id="set")

    held = [(h.count, h.kept_because is not None) for h in lines.holdings(LINE)]
    assert held == [(2, False), (1, True)]
    for _ in range(2):  # `projects` may ask again after another module failed.
        lines.delete_line(LINE)
        assert world.service.list_versions(line_id=LINE) == ()
    for version in (mine, unused):
        with pytest.raises(VersionNotFoundError):
            world.service.get_version(version)
    # It is still in the project, and still protected.
    assert world.service.get_version(shared).line_id is None
    assert [u.name for u in world.service.uses(shared)] == ["Run 3"]
    assert count(world, TestCaseRecord) == 0
    assert count(world, RowRecord) == count(world, MemberRecord) == 2

    assert [(h.count, h.kept_because is None) for h in lines.project_holdings(PROJECT)] == [
        (1, True),
        (1, False),
    ]
    lines.delete_project(PROJECT)
    with pytest.raises(VersionNotFoundError):
        world.service.get_version(outside)
    deleted = [e.object_id for e in world.audit.entries if e.action == "datasets.version_deleted"]
    assert deleted == [unused, mine, outside]


# Where rows were lost


def test_each_lost_row_counts_once_with_all_its_reasons(
    world: World, lines: DatasetsOfALine
) -> None:
    assert lines.row_steps(SCOPE) == ()
    chunks = fill(world, ["A made-up rule."] * 3)
    old = draft(
        world,
        *(chat(f"Question {n}?", f"It pays {n + 2}00 euros.") for n in range(3)),
        *(
            chat(f"Cited {n}?", f"It pays {n + 2}00 euros.", citations=(cite(chunks[n]),))
            for n in range(3)
        ),
    )
    run = world.service.support.start(old, SupportSettings())
    world.service.runs.wait(run.id)
    rows = [e.row.row_id for e in world.service.list_rows(old)]
    world.service.leave_out(old, [rows[0]], LeftOutReason.BY_USER)
    world.service.reviews.decide(
        old, rows[1], NewDecision(decision=ReviewDecision.REJECT, points=[1], seconds=5)
    )

    (step,) = lines.row_steps(SCOPE)
    assert (step.start, step.left) == (6, 1)
    assert {loss.id: loss.count for loss in step.losses} == {
        "not_supported": 3,
        "rejected": 1,
        "by_user": 1,
    }
    lost = lines.lost_items(SCOPE, step.id, "not_supported", after=None, limit=2)
    assert [item.name for item in lost] == ["Cited 0?", "Cited 1?"]
    assert lost[0].screen_path == f"/datasets/versions/{old}?row={rows[3]}"
    rest = lines.lost_items(SCOPE, step.id, "not_supported", after=lost[-1].id, limit=2)
    assert [item.name for item in rest] == ["Cited 2?"]
    assert lines.lost_items(SCOPE, step.id, "unknown", after=None, limit=2) == ()

    # The user takes a row back and rejects it in the review: one loss with two reasons.
    world.service.put_back(old, [rows[3]])
    world.service.reviews.decide(
        old, rows[3], NewDecision(decision=ReviewDecision.REJECT, points=[1], seconds=5)
    )
    world.evaluation.hidden_dataset_rows = lambda: frozenset({rows[1]})  # type: ignore[method-assign]
    items = lines.lost_items(SCOPE, step.id, "rejected", after=None, limit=10)
    assert [(item.name, item.reasons) for item in items] == [
        ("A blind test case", ("Rejected by a reviewer",)),
        (
            "Cited 0?",
            ("Rejected by a reviewer", "The passage does not support the answer"),
        ),
    ]


def test_the_newest_version_of_each_dataset_counts_unless_one_is_named(
    world: World, lines: DatasetsOfALine
) -> None:
    first = draft(world, chat("1?"))
    world.service.freeze(first)
    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    world.service.add_rows(second, [chat("2?")])
    draft(world, chat("3?"), name="Another dataset")
    draft(world, chat("4?"), line=None, name="Without a line")
    assert [s.start for s in lines.row_steps(SCOPE)] == [3]
    named = RowScope(project_id=PROJECT, line_id=LINE, version_id=first)
    assert [s.start for s in lines.row_steps(named)] == [1]


def test_overlap_names_the_strongest_cause(world: World) -> None:
    question = "How long does the branch have to decide on a water damage claim?"
    near = "How long does the branch have to decide on the water damage claim?"
    world.service.check_overlap(LINE, [TestCase(case_id="1", question=question)], test_set_id="s")
    found = world.service.find_test_overlaps(LINE, [chat("No?"), chat(near), chat(question)])
    assert found == {1: OverlapCause.NEAR_COPY, 2: OverlapCause.SAME_TEXT}
