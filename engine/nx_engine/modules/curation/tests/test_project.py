"""What curation keeps for a project, and what it leaves out. All texts are made up."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import ChunkFilter, DatasetUse
from nx_engine.contracts.projects import (
    CountedUnit,
    LineAction,
    LineParticipant,
    ProjectParticipant,
    Projects,
    RowScope,
    Stage,
    StageState,
    StepParticipant,
)
from nx_engine.contracts.security import SecretNotFoundError, Security
from nx_engine.core import db, jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FakeProjects
from nx_engine.fakes.sources import SAMPLE_START, FakeSources
from nx_engine.modules.curation.models import Base, ChunkSetRow
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.project import NOT_CUT, CurationOfAProject
from nx_engine.modules.curation.runs import Progress, RunKind
from nx_engine.modules.curation.screening import stand_in_key_name
from nx_engine.modules.curation.service import CurationService
from nx_engine.testing import BASE_URL

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import cut_all, sort_all, three
from .test_duplicates import words

__all__ = ["three"]
SCOPE = RowScope(project_id=PROJECT, line_id="line-1")


@pytest.fixture
def part(service: CurationService) -> CurationOfAProject:
    return CurationOfAProject(service.chunks)


def lost(part: CurationOfAProject) -> dict[str, int]:
    return {loss.id: loss.count for loss in part.row_steps(SCOPE)[0].losses if loss.count}


def test_every_document_is_counted_once_and_says_every_reason(
    service: CurationService, part: CurationOfAProject, add: AddDocument, three: list[str]
) -> None:
    assert isinstance(part, StepParticipant)
    [documents, passages] = part.row_steps(SCOPE)
    assert (documents.unit, documents.start, documents.left) == (CountedUnit.DOCUMENT, 3, 3)
    assert (passages.unit, passages.left) == (
        CountedUnit.PASSAGE,
        service.chunks.state(PROJECT).chunks,
    )

    service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))
    empty, new, unsorted = (
        add("Empty.pdf", " "),
        add("New.pdf", words(8, 30)),
        add("Unsorted.pdf", words(9, 30)),
    )
    sort_all(service, [empty.id, new.id])
    assert lost(part) == {"copy": 1, "not_sorted": 1, NOT_CUT: 2}
    cut_all(service)
    assert lost(part) == {"copy": 1, "not_sorted": 1, "no_text": 1}
    # A document without text was looked at, so it does not wait for another run.
    assert service.chunks.state(PROJECT).to_cut == 0

    service.runs.now(RunKind.PRIVACY, PROJECT)
    service.screening.decide(unsorted.id, release=False, seen=[])
    assert lost(part) == {"copy": 1, "held": 1, "no_text": 1}
    [item] = part.lost_items(SCOPE, "documents", "held", after=None, limit=10)
    assert (item.id, item.name) == (unsorted.id, "Unsorted.pdf")
    assert item.reasons == ["On hold because of personal data", "Without a category"]
    assert item.screen_path == f"/curation/privacy/documents/{unsorted.id}?project={PROJECT}"


def test_a_long_list_comes_in_pages(
    service: CurationService, part: CurationOfAProject, add: AddDocument
) -> None:
    ids = sorted(add(f"Sample {n}.pdf", words(n + 1, 20)).id for n in range(5))
    first = part.lost_items(SCOPE, "documents", "not_sorted", after=None, limit=3)
    rest = part.lost_items(SCOPE, "documents", "not_sorted", after=first[-1].id, limit=3)
    assert [item.id for item in (*first, *rest)] == ids
    assert part.lost_items(SCOPE, "passages", "not_sorted", after=None, limit=3) == []


def test_nothing_is_left_of_a_deleted_project(
    service: CurationService, part: CurationOfAProject, three: list[str]
) -> None:
    assert isinstance(part, ProjectParticipant)
    rules = PrivacyRules(actions={"person": PrivacyAction.STAND_IN})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    service.runs.now(RunKind.PRIVACY, PROJECT)
    cut_all(service)
    ids = [row.id for row in service.list_chunks(ChunkFilter(PROJECT)).items]
    service.record_use(DatasetUse("version-1", "SAMPLE v1", tuple(ids)))
    service.samples.draw(PROJECT, 1)
    service.edits.drop(PROJECT, ids[:1])
    assert registry.get(Security).secrets.get(stand_in_key_name(PROJECT))
    holdings = {row.kind: row.count for row in part.project_holdings(PROJECT)}
    assert holdings["categories"] == 1 and holdings["chunks"] > 0
    assert holdings["changes to chunks by hand"] == 1

    part.delete_project(PROJECT)
    with db.read_session() as session:
        left = {
            table.name: session.scalar(sa.select(sa.func.count()).select_from(table))
            for table in Base.metadata.sorted_tables
        }
    assert {name: count for name, count in left.items() if count} == {}
    with pytest.raises(SecretNotFoundError):
        registry.get(Security).secrets.get(stand_in_key_name(PROJECT))
    assert part.project_holdings(PROJECT) == []
    actions = [entry.action for entry in logged()]
    part.delete_project(PROJECT)  # twice does no harm, and leaves no second entry
    assert [entry.action for entry in logged()] == actions
    assert actions.count("curation.project_data_deleted") == 1


def test_work_that_has_not_ended_blocks_the_delete(
    service: CurationService, part: CurationOfAProject, three: list[str]
) -> None:
    may_end = threading.Event()

    def wait_for_the_test(project_id: str, progress: Progress) -> None:
        may_end.wait(30)

    service.runs.work[RunKind.PRIVACY] = wait_for_the_test
    job = service.runs.start(RunKind.PRIVACY, PROJECT)
    [blocker] = part.project_blockers(PROJECT, LineAction.DELETE)
    assert blocker.job_id == job.id
    assert "Check documents for personal data" in blocker.reason
    may_end.set()
    jobs.wait(job.id)
    assert part.project_blockers(PROJECT, LineAction.DELETE) == []


def test_the_app_asks_this_module(settings: Settings) -> None:
    here = replace(settings, disable_modules=settings.disable_modules - {"projects"})
    signed_in = {"Authorization": f"Bearer {settings.token}"}
    owner = {"owner_name": "Sample Owner"}
    with TestClient(create_app(here), BASE_URL, headers=signed_in) as client:
        project = {"name": "SAMPLE", "business_unit": "Sample unit", **owner}
        project_id = client.post("/api/v1/projects", json=project).json()["id"]
        line = {"name": "SAMPLE", "task_description": "Sample task", **owner}
        line_id = client.post(f"/api/v1/projects/{project_id}/lines", json=line).json()["id"]
        found = client.get(f"/api/v1/projects/lines/{line_id}/row-steps").json()
    assert "curation" not in [one["module"] for one in found["missing"]]
    steps = [step["title"] for step in found["steps"] if step["module"] == "curation"]
    assert steps == ["Choose documents", "Cut into passages"]


def test_a_model_line_shows_how_far_the_documents_are(
    service: CurationService, part: CurationOfAProject, add: AddDocument, sources: FakeSources
) -> None:
    assert isinstance(part, LineParticipant)
    projects = registry.get(Projects)
    assert isinstance(projects, FakeProjects)
    line_id = CLAIMS_LINE_ID
    projects.lines[line_id] = replace(projects.lines[line_id], project_id=PROJECT)

    def now() -> tuple[StageState, str]:
        status = part.stage_status(line_id, Stage.CURATE)
        return status.state, status.reason

    assert now() == (StageState.WAITING, "There is no document that can be used yet.")
    ids = [add("Guide.pdf", "Claims are paid. " + words(1, 40)).id]
    assert now()[0] is StageState.NOT_STARTED
    service.classification.run(PROJECT, Progress())
    assert now() == (StageState.NEEDS_ATTENTION, "One document is not in a category for sure.")
    sort_all(service, ids)
    cut_all(service)
    assert now() == (StageState.DONE, "1 passage from 1 document.")
    changed_at = part.stage_status(line_id, Stage.CURATE).changed_at
    assert changed_at is not None

    cut_all(service)
    assert part.stage_status(line_id, Stage.CURATE).changed_at == changed_at, "nothing was cut"
    with db.session() as session:  # the made-up documents have fixed dates
        session.execute(sa.update(ChunkSetRow).values(finished_at=SAMPLE_START))
    add("Guide.pdf", "Claims are paid late. " + words(1, 40), document_id=ids[0])
    assert now()[0] is StageState.OUT_OF_DATE

    rules = PrivacyRules(actions={"email": PrivacyAction.HOLD})
    service.screening.save_rules(PROJECT, rules, service.screening.rules(PROJECT).number)
    add("Letter.txt", "Write to anna@example.com. " + words(2, 40))
    service.runs.now(RunKind.PRIVACY, PROJECT)
    assert now() == (
        StageState.NEEDS_ATTENTION,
        "One document is on hold because of personal data.",
    )
