"""The contract tests. They run against the fake and against the real module."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from nx_engine.contracts.projects import (
    LineArchivedError,
    LineEvent,
    LineNotFoundError,
    Outcome,
    ProjectNotFoundError,
    Projects,
    ProjectsError,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.core.db import Database
from nx_engine.fakes import projects as fake

from .support import real_with_sample_data


@pytest.fixture(params=["fake", "real"])
def make(request: pytest.FixtureRequest, workspace: Database) -> Callable[[], Projects]:
    return fake.FakeProjects if request.param == "fake" else real_with_sample_data


def _event(**changes: object) -> LineEvent:
    values: dict[str, object] = {
        "stage": Stage.TRAIN,
        "summary": "Training started.",
        "trigger": Trigger(kind=TriggerKind.USER, name="Sample Owner"),
        "outcome": Outcome.STARTED,
    }
    return LineEvent(**(values | changes))  # type: ignore[arg-type]


def test_satisfies_the_interface(make: Callable[[], Projects]) -> None:
    assert isinstance(make(), Projects)


def test_get_returns_the_project(make: Callable[[], Projects]) -> None:
    assert make().get(fake.CLAIMS_PROJECT_ID).id == fake.CLAIMS_PROJECT_ID


def test_get_line_belongs_to_its_project(make: Callable[[], Projects]) -> None:
    assert make().get_line(fake.CLAIMS_LINE_ID).project_id == fake.CLAIMS_PROJECT_ID


def test_unknown_ids_say_what_to_do(make: Callable[[], Projects]) -> None:
    projects = make()
    with pytest.raises(ProjectNotFoundError) as no_project:
        projects.get("nope")
    with pytest.raises(LineNotFoundError) as no_line:
        projects.get_line("nope")
    with pytest.raises(LineNotFoundError):
        projects.log("nope", _event())
    for error in (no_project.value, no_line.value):
        assert isinstance(error, ProjectsError)
        assert error.code.startswith("projects.")
        assert "nope" in error.detail
        assert error.next_step


def test_projects_are_listed_oldest_first(make: Callable[[], Projects]) -> None:
    listed = [project.id for project in make().list_projects()]
    assert listed == [fake.CLAIMS_PROJECT_ID, fake.SERVICE_PROJECT_ID]


def test_lines_of_two_projects_never_mix(make: Callable[[], Projects]) -> None:
    projects = make()
    claims = projects.list_lines(fake.CLAIMS_PROJECT_ID, include_archived=True)
    service = projects.list_lines(fake.SERVICE_PROJECT_ID, include_archived=True)
    assert {line.project_id for line in claims} == {fake.CLAIMS_PROJECT_ID}
    assert {line.project_id for line in service} == {fake.SERVICE_PROJECT_ID}


def test_archived_lines_are_left_out_unless_asked_for(make: Callable[[], Projects]) -> None:
    projects = make()
    shown = {line.id for line in projects.list_lines(fake.CLAIMS_PROJECT_ID)}
    everything = {
        line.id for line in projects.list_lines(fake.CLAIMS_PROJECT_ID, include_archived=True)
    }
    assert everything - shown == {fake.ARCHIVED_LINE_ID}


def test_an_archived_line_is_read_only(make: Callable[[], Projects]) -> None:
    projects = make()
    assert projects.require_writable(fake.CLAIMS_LINE_ID).id == fake.CLAIMS_LINE_ID
    with pytest.raises(LineArchivedError):
        projects.require_writable(fake.ARCHIVED_LINE_ID)


def test_log_keeps_the_event_and_adds_the_time(make: Callable[[], Projects]) -> None:
    projects = make()
    before = datetime.now(UTC)
    entry = projects.log(fake.CLAIMS_LINE_ID, _event(run_id="run-1", job_id="job-1"))
    assert entry.line_id == fake.CLAIMS_LINE_ID
    assert entry.project_id == fake.CLAIMS_PROJECT_ID
    assert entry.event.trigger.kind is TriggerKind.USER
    assert before <= entry.at <= datetime.now(UTC)


def test_log_keeps_a_given_time(make: Callable[[], Projects]) -> None:
    at = datetime(2026, 12, 2, 3, 4, tzinfo=UTC)
    assert make().log(fake.CLAIMS_LINE_ID, _event(at=at)).at == at


def test_the_end_of_a_run_is_logged_even_when_the_line_is_archived(
    make: Callable[[], Projects],
) -> None:
    entry = make().log(fake.ARCHIVED_LINE_ID, _event(outcome=Outcome.SUCCEEDED))
    assert entry.event.outcome is Outcome.SUCCEEDED


def test_the_sample_data_is_labelled_as_made_up() -> None:
    projects = fake.FakeProjects()
    names = [p.name for p in projects.projects.values()]
    names += [line.name for line in projects.lines.values()]
    assert all(name.startswith("Sample: ") for name in names)
