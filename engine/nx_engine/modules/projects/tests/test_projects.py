"""Projects and model lines: what the screens can do with them."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.projects import (
    Budget,
    InUseError,
    LineAction,
    LineArchivedError,
    LineBlocker,
    LineEvent,
    LineHolding,
    LineNotFoundError,
    NameNotValidError,
    NameTakenError,
    Outcome,
    ProjectNotFoundError,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
    WrongNameError,
)
from nx_engine.contracts.security import Audit
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.projects import names
from nx_engine.modules.projects.service import (
    DataFolderError,
    DeletionFailedError,
    ProjectsService,
)

from .support import Keeper, a_line, a_project

ALL = PageRequest(limit=200)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """`training` is off here, also when the app has it."""
    return replace(settings, disable_modules=settings.disable_modules | {"training", "distill"})


@pytest.fixture
def audit(workspace: Database) -> FakeAudit:
    log = FakeAudit()
    registry.current().provide(Audit, log)
    return log


@pytest.fixture
def projects(workspace: Database, audit: FakeAudit) -> ProjectsService:
    service = registry.get(Projects)
    assert isinstance(service, ProjectsService)
    return service


# --- Names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Reclamações 🧾",
        "تصنيف المطالبات",
        "דוח תביעות 2026",
        "保険金請求の振り分け",
        "👩🏽‍🚒 Fire claims",
        "x" * names.MAX_LENGTH,
        "<b>Triage</b> & 'co'",
    ],
)
def test_names_in_any_script_come_back_as_they_were(projects: ProjectsService, name: str) -> None:
    project = projects.create_project(a_project(name))
    line = projects.create_line(project.id, a_line(name))
    assert projects.get(project.id).name == name
    assert projects.get_line(line.id).name == name


def test_a_name_is_tidied(projects: ProjectsService) -> None:
    assert projects.create_project(a_project("  Sample:\tClaims \n")).name == "Sample: Claims"
    # These characters would show "exe.pdf" for "fdp.exe".
    assert projects.create_project(a_project("a\u202efdp.exe")).name == "afdp.exe"


@pytest.mark.parametrize("name", ["", "   ", "\n", "\u202e", "x" * (names.MAX_LENGTH + 1)])
def test_a_name_that_nobody_can_read_is_refused(projects: ProjectsService, name: str) -> None:
    with pytest.raises(NameNotValidError):
        projects.create_project(a_project(name))


def test_the_same_name_twice_in_one_project_is_refused_with_a_suggestion(
    projects: ProjectsService,
) -> None:
    first = projects.create_project(a_project("Sample: One"))
    second = projects.create_project(a_project("Sample: Two"))
    projects.create_line(first.id, a_line("Triage"))
    projects.create_line(first.id, a_line("Triage 2"))
    for name in ("Triage", "triage", "TRIAGE ", "Ｔriage"):
        with pytest.raises(NameTakenError) as error:
            projects.create_line(first.id, a_line(name))
        assert "3”" in error.value.next_step
    # In another project the name is free.
    assert projects.create_line(second.id, a_line("Triage")).name == "Triage"


def test_the_name_of_an_archived_line_stays_taken(projects: ProjectsService) -> None:
    project = projects.create_project(a_project())
    projects.archive_line(projects.create_line(project.id, a_line("Triage")).id)
    with pytest.raises(NameTakenError, match="an archived model line"):
        projects.create_line(project.id, a_line("Triage"))


def test_a_long_name_still_gets_a_suggestion_that_fits() -> None:
    name = "x" * names.MAX_LENGTH
    free = names.suggest(name, {names.key_of(name)})
    assert len(free) == names.MAX_LENGTH
    assert free.endswith(" 2")


# --- Changing ------------------------------------------------------------------------------------


def test_a_project_keeps_what_the_user_filled_in(projects: ProjectsService, tmp_path: Path) -> None:
    folder = tmp_path / "Schäden 2026"
    folder.mkdir()
    made = projects.create_project(
        a_project(
            cost_centre=" CC-1 ",
            budget=Budget(amount_micros=9_007_199_254_740_993, currency="EUR"),
            data_folder=f'"{folder}"',
        )
    )
    assert made == projects.get(made.id)
    assert made.cost_centre == "CC-1"
    assert made.budget == Budget(amount_micros=9_007_199_254_740_993, currency="EUR")
    assert made.data_folder == str(folder)
    changed = projects.change_project(made.id, a_project("Sample: New name"))
    assert (changed.name, changed.budget, changed.data_folder) == ("Sample: New name", None, None)
    assert changed.created_at == made.created_at


@pytest.mark.parametrize("folder", ["claims", "./claims", "/there/is/no/such/folder"])
def test_a_data_folder_has_to_be_there(projects: ProjectsService, folder: str) -> None:
    with pytest.raises(DataFolderError):
        projects.create_project(a_project(data_folder=folder))


def test_every_change_is_in_the_activity_log(projects: ProjectsService, audit: FakeAudit) -> None:
    project = projects.create_project(a_project())
    projects.change_project(project.id, a_project("Sample: Renamed"))
    projects.change_project(project.id, a_project("Sample: Renamed"))  # nothing changes
    line = projects.create_line(project.id, a_line())
    projects.change_line(line.id, a_line("Sample: Other"))
    projects.archive_line(line.id)
    projects.archive_line(line.id)  # nothing changes
    projects.restore_line(line.id)
    projects.archive_project(project.id)
    projects.restore_project(project.id)
    projects.delete_project(project.id, confirm_name="Sample: Renamed")
    assert audit.actions() == [
        "projects.project_created",
        "projects.project_changed",
        "projects.line_created",
        "projects.line_changed",
        "projects.line_archived",
        "projects.line_restored",
        "projects.project_archived",
        "projects.project_restored",
        "projects.line_deleted",
        "projects.project_deleted",
    ]


def test_without_an_activity_log_nothing_is_changed(
    projects: ProjectsService, audit: FakeAudit
) -> None:
    audit.available = False
    with pytest.raises(Exception, match="log"):
        projects.create_project(a_project())
    audit.available = True
    assert projects.list_projects(include_archived=True) == []


# --- Archiving -----------------------------------------------------------------------------------


def test_an_archived_line_can_only_be_restored(projects: ProjectsService) -> None:
    project = projects.create_project(a_project())
    line = projects.create_line(project.id, a_line())
    assert projects.archive_line(line.id).is_archived
    with pytest.raises(LineArchivedError):
        projects.change_line(line.id, a_line("Sample: Other"))
    assert projects.list_lines(project.id) == []
    assert not projects.restore_line(line.id).is_archived
    assert projects.change_line(line.id, a_line("Sample: Other")).name == "Sample: Other"


def test_the_lines_of_an_archived_project_are_read_only(projects: ProjectsService) -> None:
    project = projects.create_project(a_project())
    line = projects.create_line(project.id, a_line())
    projects.archive_project(project.id)
    for change in (
        lambda: projects.require_writable(line.id),
        lambda: projects.change_line(line.id, a_line("Sample: Other")),
        lambda: projects.create_line(project.id, a_line("Sample: New")),
        lambda: projects.change_project(project.id, a_project("Sample: Other")),
    ):
        with pytest.raises(LineArchivedError) as error:
            change()
        assert "Restore the project" in error.value.next_step
    projects.restore_project(project.id)
    assert projects.require_writable(line.id).id == line.id


@pytest.mark.parametrize("what", ["archive", "delete"])
def test_a_line_with_a_running_job_or_a_live_endpoint_is_refused(
    projects: ProjectsService, what: str
) -> None:
    training, serving = Keeper("training"), Keeper("serving")
    projects.register(training)
    projects.register(serving)
    project = projects.create_project(a_project())
    line = projects.create_line(project.id, a_line())
    training.blocking[line.id] = [
        LineBlocker(reason="“Train run 7” is running.", next_step="Stop it first.", job_id="j7")
    ]
    serving.blocking[line.id] = [
        LineBlocker(reason="Version 3 is live.", next_step="Stop the endpoint first.")
    ]
    doing = {
        "archive": (
            lambda: projects.archive_line(line.id),
            lambda: projects.archive_project(project.id),
        ),
        "delete": (
            lambda: projects.delete_line(line.id, confirm_name=line.name),
            lambda: projects.delete_project(project.id, confirm_name=project.name),
        ),
    }[what]
    for do in doing:
        with pytest.raises(InUseError) as error:
            do()
        assert "“Train run 7” is running." in error.value.detail
        assert error.value.next_step == "Stop it first."
    assert training.asked[0] == (line.id, LineAction(what))
    assert not projects.get_line(line.id).is_archived
    assert training.deleted == []
    training.blocking.clear()
    with pytest.raises(InUseError, match="Version 3 is live"):
        doing[0]()


def test_a_part_that_cannot_answer_stops_the_change(projects: ProjectsService) -> None:
    keeper = Keeper("training")
    keeper.breaks = True
    projects.register(keeper)
    line = projects.create_line(projects.create_project(a_project()).id, a_line())
    with pytest.raises(InUseError, match="could not say whether something is running"):
        projects.archive_line(line.id)


# --- Deleting ------------------------------------------------------------------------------------


def test_deleting_needs_the_name(projects: ProjectsService) -> None:
    project = projects.create_project(a_project("Sample: Claims"))
    line = projects.create_line(project.id, a_line("Sample: Triage"))
    for typed in ("", "sample: triage", "Sample: Triag"):
        with pytest.raises(WrongNameError):
            projects.delete_line(line.id, confirm_name=typed)
    with pytest.raises(WrongNameError):
        projects.delete_project(project.id, confirm_name="Sample: Triage")
    projects.delete_line(line.id, confirm_name="Sample: Triage")
    with pytest.raises(LineNotFoundError):
        projects.get_line(line.id)
    projects.delete_project(project.id, confirm_name="Sample: Claims")
    with pytest.raises(ProjectNotFoundError):
        projects.get(project.id)


def test_a_dataset_that_another_line_uses_stays_and_the_app_says_so(
    projects: ProjectsService,
) -> None:
    datasets = Keeper("datasets")
    projects.register(datasets)
    line = projects.create_line(projects.create_project(a_project()).id, a_line())
    datasets.keeping[line.id] = [
        LineHolding(kind="dataset versions", count=2),
        LineHolding(kind="dataset versions", count=1, kept_because="“Fraud flags” uses it."),
        LineHolding(kind="drafts", count=0),
    ]
    assert projects.line_loss(line.id).holdings == [
        LineHolding(kind="dataset versions", count=2),
        LineHolding(kind="dataset versions", count=1, kept_because="“Fraud flags” uses it."),
    ]


def test_deleting_a_project_deletes_its_lines_first(projects: ProjectsService) -> None:
    keeper = Keeper()
    projects.register(keeper)
    project = projects.create_project(a_project())
    other = projects.create_project(a_project("Sample: Other"))
    lines = [projects.create_line(project.id, a_line(f"Sample: {n}")) for n in range(2)]
    projects.archive_line(lines[0].id)
    stays = projects.create_line(other.id, a_line())
    keeper.keeping[lines[1].id] = [LineHolding(kind="dataset versions", count=3)]
    keeper.keeping[project.id] = [LineHolding(kind="sources", count=1)]
    assert projects.project_loss(project.id).holdings == [
        LineHolding(kind="model lines", count=2),
        LineHolding(kind="dataset versions", count=3),
        LineHolding(kind="sources", count=1),
    ]
    projects.delete_project(project.id, confirm_name=project.name)
    assert keeper.deleted == [lines[0].id, lines[1].id, project.id]
    assert projects.get_line(stays.id) == stays


def test_a_deletion_that_fails_half_way_can_be_repeated(
    projects: ProjectsService, audit: FakeAudit
) -> None:
    first, second = Keeper("datasets"), Keeper("training")
    projects.register(first)
    projects.register(second)
    line = projects.create_line(projects.create_project(a_project()).id, a_line())

    def fail(line_id: str) -> None:
        raise OSError("made to fail")

    second.delete_line = fail  # type: ignore[method-assign]
    with pytest.raises(DeletionFailedError, match="only partly deleted"):
        projects.delete_line(line.id, confirm_name=line.name)
    assert projects.get_line(line.id) == line
    del second.delete_line
    projects.delete_line(line.id, confirm_name=line.name)
    assert first.deleted == [line.id, line.id]
    assert second.deleted == [line.id]


# --- Stage ---------------------------------------------------------------------------------------


def test_the_stage_follows_the_run_log_and_never_goes_back(projects: ProjectsService) -> None:
    line = projects.create_line(projects.create_project(a_project()).id, a_line())
    assert line.stage is Stage.CONNECT

    def log(stage: Stage, outcome: Outcome) -> Stage:
        trigger = Trigger(kind=TriggerKind.USER, name="Sample Owner")
        projects.log(line.id, LineEvent(stage=stage, summary="x", trigger=trigger, outcome=outcome))
        return projects.get_line(line.id).stage

    assert log(Stage.TRAIN, Outcome.FAILED) is Stage.CONNECT
    assert log(Stage.TRAIN, Outcome.STARTED) is Stage.TRAIN
    assert log(Stage.SERVE, Outcome.SUCCEEDED) is Stage.SERVE
    assert log(Stage.TRAIN, Outcome.STARTED) is Stage.SERVE


# --- The API -------------------------------------------------------------------------------------

PROJECT = {"name": "Sample: Claims", "business_unit": "Sample Insurance", "owner_name": "Dana"}
LINE = {"name": "Sample: Triage", "task_description": "Sort a claim.", "owner_name": "Dana"}


def test_two_projects_never_show_each_others_lines(client: TestClient) -> None:
    ids = []
    for name in ("Sample: One", "Sample: Two"):
        project = client.post("/api/v1/projects", json=PROJECT | {"name": name}).json()
        line = client.post(f"/api/v1/projects/{project['id']}/lines", json=LINE).json()
        ids.append((project["id"], line["id"]))
    for query in ("", "?archived=true", "?text=triage", "?text=sort", "?limit=1"):
        for project_id, line_id in ids:
            found = client.get(f"/api/v1/projects/{project_id}/lines{query}").json()
            assert [line["id"] for line in found["items"]] == [line_id], query
            assert found["next_cursor"] is None
    # A cursor from one project does not open the other one either.
    for n in range(3):
        body = LINE | {"name": f"Sample: More {n}"}
        client.post(f"/api/v1/projects/{ids[0][0]}/lines", json=body)
    cursor = client.get(f"/api/v1/projects/{ids[0][0]}/lines?limit=2").json()["next_cursor"]
    found = client.get(f"/api/v1/projects/{ids[1][0]}/lines?cursor={cursor}").json()["items"]
    assert {line["project_id"] for line in found} <= {ids[1][0]}


def test_the_search_takes_signs_as_they_are(client: TestClient) -> None:
    project = client.post("/api/v1/projects", json=PROJECT).json()["id"]
    for name in ("100% done", "1000 done", "ÄRGER"):
        client.post(f"/api/v1/projects/{project}/lines", json=LINE | {"name": name})

    def find(text: str) -> list[str]:
        found = client.get(f"/api/v1/projects/{project}/lines", params={"text": text}).json()
        return [line["name"] for line in found["items"]]

    assert find("100%") == ["100% done"]
    assert find("ärger") == ["ÄRGER"]
    assert find("_") == []


def test_the_routes(client: TestClient) -> None:
    budget = {"amount_micros": "9007199254740993", "currency": "EUR"}
    made = client.post("/api/v1/projects", json=PROJECT | {"budget": budget})
    assert made.status_code == 201
    project = made.json()
    assert project["budget"] == budget
    assert client.get("/api/v1/projects").json() == {"items": [project], "next_cursor": None}
    at = f"/api/v1/projects/{project['id']}"
    assert client.get(at).json() == project
    line = client.post(f"{at}/lines", json=LINE).json()
    assert line["stage"] == "connect"
    assert line["read_only_reason"] is None
    line_at = f"/api/v1/projects/lines/{line['id']}"
    assert client.get(line_at).json() == line
    renamed = client.put(line_at, json=LINE | {"name": "Sample: Other"}).json()
    assert renamed["name"] == "Sample: Other"

    archived = client.post(f"{line_at}/archive").json()
    assert archived["archived_at"] is not None
    assert "Restore it" in archived["read_only_reason"]
    refused = client.put(line_at, json=LINE)
    assert (refused.status_code, refused.json()["code"]) == (409, "projects.line_archived")
    assert client.get(f"{at}/lines").json()["items"] == []
    client.post(f"{line_at}/restore")
    client.post(f"{at}/archive")
    assert "Restore the project" in client.get(line_at).json()["read_only_reason"]
    assert client.get("/api/v1/projects").json()["items"] == []
    assert len(client.get("/api/v1/projects?archived=true").json()["items"]) == 1
    client.post(f"{at}/restore")

    assert client.get(f"{at}/loss").json() == {
        "blockers": [],
        "deleted": [{"kind": "model lines", "count": 1, "kept_because": None}],
        "kept": [],
    }
    wrong = client.delete(at, params={"confirm_name": "no"})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "projects.wrong_name")
    assert client.delete(line_at, params={"confirm_name": "Sample: Other"}).status_code == 204
    assert client.get(line_at).status_code == 404
    assert client.delete(at, params={"confirm_name": project["name"]}).status_code == 204
    assert client.get(at).status_code == 404


def test_a_second_name_gives_a_conflict_with_a_suggestion(client: TestClient) -> None:
    client.post("/api/v1/projects", json=PROJECT)
    answer = client.post("/api/v1/projects", json=PROJECT)
    assert answer.status_code == 409
    assert answer.json()["code"] == "projects.name_taken"
    assert "“Sample: Claims 2”" in answer.json()["next_step"]
