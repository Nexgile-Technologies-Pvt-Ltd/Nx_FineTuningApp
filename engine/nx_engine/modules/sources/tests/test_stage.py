"""What the pipeline of a model line says about its documents."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import update

from nx_engine.contracts.projects import LineAction, LineParticipant, Stage, StageState, StageStatus
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, SERVICE_LINE_ID
from nx_engine.modules.sources.models import DocumentRow, SourceRow, SyncRow
from nx_engine.modules.sources.review import DecisionKind
from nx_engine.modules.sources.tests.standins import World


@pytest.fixture
def world() -> World:
    return World()


def status(world: World, line_id: str = CLAIMS_LINE_ID) -> StageStatus:
    return world.service.of_a_project.stage_status(line_id, Stage.CONNECT)


def test_from_no_source_to_ready_documents(world: World, tmp_path: Path) -> None:
    part = world.service.of_a_project
    assert isinstance(part, LineParticipant)
    first = status(world)
    assert (first.state, first.changed_at) == (StageState.NOT_STARTED, None)
    assert first.screen_path == f"/sources?project={CLAIMS_PROJECT_ID}"

    (tmp_path / "good.txt").write_text("made up")
    (tmp_path / "doubt.txt").write_text("confidence 0.4\nmade up")
    source = world.service.create_source(
        CLAIMS_PROJECT_ID, "Shared", "local_folder", {"folder": str(tmp_path)}
    )
    assert status(world).reason == "No source has been synced yet."
    job_id = world.service.start_sync(source.id)
    now = status(world)
    assert (now.state, now.reason) == (StageState.RUNNING, "Sync of “Shared”.")
    assert [run.job_id for run in now.active_runs] == [job_id]

    world.work()
    now = status(world)
    assert (now.state, now.reason) == (
        StageState.NEEDS_ATTENTION,
        "1 document waits for a person to check.",
    )
    assert now.screen_path == f"/sources/review?project={CLAIMS_PROJECT_ID}"
    queue = world.service.review.queue(CLAIMS_PROJECT_ID)
    before = world.clock()
    world.service.review.decide(
        CLAIMS_PROJECT_ID, DecisionKind.ACCEPT, queue.as_of, code="low_confidence"
    )
    done = status(world)
    assert (done.state, done.reason) == (StageState.DONE, "2 documents are ready.")
    assert done.changed_at is not None and done.changed_at > before
    assert status(world, SERVICE_LINE_ID).state is StageState.NOT_STARTED, "another project"

    assert list(part.blockers(CLAIMS_LINE_ID, LineAction.DELETE)) == []
    assert list(part.holdings(CLAIMS_LINE_ID)) == []
    part.delete_line(CLAIMS_LINE_ID)
    assert status(world) == done, "the documents belong to the project"


def test_what_needs_a_person(world: World, tmp_path: Path) -> None:
    (tmp_path / "good.txt").write_text("made up")
    source = world.service.create_source(
        CLAIMS_PROJECT_ID, "Shared", "local_folder", {"folder": str(tmp_path)}
    )
    world.service.start_sync(source.id)
    world.work()
    assert status(world).state is StageState.DONE

    def change(table: type, **values: object) -> StageStatus:
        with world.session() as session:
            session.execute(update(table).values(**values))
        return status(world)

    held = change(DocumentRow, state="held")
    assert held.state is StageState.NEEDS_ATTENTION
    assert held.reason.startswith("1 document waits for a person, because it is unusual")
    assert change(DocumentRow, state="stored").state is StageState.RUNNING
    empty = change(DocumentRow, state="skipped")
    assert empty.reason == "The sources have no document that can be used."
    failed = change(SyncRow, state="failed", error="No access. Made up.")
    assert (failed.state, failed.reason) == (
        StageState.FAILED,
        "The last sync of “Shared” failed. No access. Made up.",
    )
    assert failed.screen_path == f"/sources/connections/{source.id}?project={CLAIMS_PROJECT_ID}"
    asked = change(SourceRow, question={"code": "made up"})
    assert asked.state is StageState.NEEDS_ATTENTION
    assert "waits for a decision" in asked.reason
