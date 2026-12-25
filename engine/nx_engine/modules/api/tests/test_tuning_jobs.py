"""What the app keeps of a tuning job, on SQLite and on PostgreSQL. `tests/api/test_tuning.py` has the whole way."""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import artifacts, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.api.agents.inside import AnswerError
from nx_engine.modules.api.tuning import files, jobs, keeper, show
from nx_engine.modules.api.tuning.lines import TuningChoices, change, settings_of
from nx_engine.modules.api.tuning.wire import NewTuningJob, NotHereError, RefusedOrderError

LINE = CLAIMS_LINE_ID


@pytest.fixture
def settings(settings: Settings) -> Settings:
    played = {"projects", "catalogue", "training", "registry", "datasets"}
    return replace(settings, disable_modules=settings.disable_modules | played)


@pytest.fixture(autouse=True)
def ready(workspace: object) -> None:
    change(
        LINE,
        TuningChoices(
            names={"gpt-sample": OPEN_STUDENT_ID}, written_by="people", licence="Our own"
        ),
    )


def send(rows: int = 3, last: str = "", **how: Any) -> str:
    row = {
        "messages": [
            {"role": "user", "content": "SAMPLE: a train ride"},
            {"role": "assistant", "content": "travel"},
        ]
    }
    content = "\n".join([json.dumps(row)] * rows + [last])
    return files.add(LINE, "claims.jsonl", io.BytesIO(content.encode()), **how).id


def order(file_id: str, **more: Any) -> str:
    return jobs.create(LINE, NewTuningJob(model="gpt-sample", training_file=file_id, **more)).id


def noted(action: str) -> int:
    return len(registry.get(Security).audit.search(AuditFilter(action=action)).entries)


class App:
    """Answers the calls of a job. It says no to the first one until somebody has done something."""

    def __init__(self, status: int = 409) -> None:
        self.calls: list[str] = []
        self.status = status
        self.detail = "Nobody has looked yet."

    def __call__(self, method: str, path: str, body: object) -> Any:
        self.calls.append(f"{method} {path}")
        raise AnswerError(self.status, {"detail": self.detail, "next_step": "Look at it."})


def test_the_choices_of_a_person_are_kept_and_noted() -> None:
    first = settings_of(LINE)
    assert (first.names, list(first.missing)) == ({"gpt-sample": OPEN_STUDENT_ID}, [])
    change(LINE, TuningChoices(written_by="model"))
    assert list(settings_of(LINE).missing) == [
        "which model wrote the answers",
        "what allows the use of the data",
    ]
    assert noted("api.tuning_settings_changed") == 2


def test_a_file_that_is_refused_is_not_kept() -> None:
    with pytest.raises(RefusedOrderError, match="Line 4: it is not JSON"):
        send(3, "travel, 12 EUR")
    assert files.listed(LINE, after=None, limit=10, newest_first=True) == ([], False)
    assert noted("api.tuning_file_added") == 0


def test_a_file_stays_while_a_job_needs_it_and_goes_when_its_time_is_over() -> None:
    needed, old, new = send(keep=timedelta(0)), send(keep=timedelta(0)), send()
    job_id = order(needed)
    with pytest.raises(files.FileUsedError):
        files.remove(LINE, needed)
    files.remove_old()
    rows, _ = files.listed(LINE, after=None, limit=10, newest_first=False)
    assert [row.id for row in rows] == [needed, new]
    with pytest.raises(NotHereError):
        files.find(LINE, old)
    jobs.cancel(LINE, job_id, App())
    files.remove_old()
    assert [row.id for row in files.listed(LINE, after=None, limit=10, newest_first=True)[0]] == [
        new
    ]
    # The same rows were sent three times. The bytes are there as long as one of them needs them.
    assert files.content_of(files.find(LINE, new)).read().count(b"travel") == 3


def test_pages_go_on_after_the_last_one() -> None:
    ids = [order(send(), metadata={"team": "ab"[n % 2]}) for n in range(5)]
    first, more = jobs.listed(LINE, after=None, limit=2)
    assert ([row.id for row in first], more) == ([ids[4], ids[3]], True)
    rest, more = jobs.listed(LINE, after=ids[3], limit=5)
    assert ([row.id for row in rest], more) == ([ids[2], ids[1], ids[0]], False)
    theirs, _ = jobs.listed(LINE, after=None, limit=5, metadata={"team": "b"})
    assert [row.id for row in theirs] == [ids[3], ids[1]]
    assert list(jobs.open_ids()) == ids


def test_two_callers_never_do_the_same_step() -> None:
    job_id, calls = order(send()), []

    def slow(method: str, path: str, body: object) -> Mapping[str, Any]:
        # In the middle of the first call, somebody else asks for the same job.
        calls.append(path)
        jobs.advance(job_id, App())
        raise AnswerError(409, {"detail": "Later.", "next_step": "Wait."})

    jobs.advance(job_id, slow)
    assert calls == ["/datasets/versions"]
    assert (jobs.find(LINE, job_id).waits or {})["detail"] == "Later."
    # Afterwards anybody can go on.
    app = App()
    jobs.advance(job_id, app)
    assert app.calls == ["POST /datasets/versions"]


def test_a_job_that_waits_says_it_once_and_not_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    job_id, app = order(send()), App()
    for _ in range(3):
        jobs.advance(job_id, app)
    row = jobs.find(LINE, job_id)
    assert show.job_view(row).status == "validating_files"
    assert [it.message for it in show.events_of(row) if it.level == "warn"] == [
        "The job waits for a person. Nobody has looked yet. Look at it."
    ]
    monkeypatch.setattr(jobs, "WAITS_FOR_A_PERSON", timedelta(days=-1))
    jobs.advance(job_id, app)
    ended = show.job_view(jobs.find(LINE, job_id))
    assert ended.status == "failed" and ended.error
    assert ended.error.code == "nobody_decided"
    assert noted("api.tuning_job_ended") == 1


def test_the_id_of_an_event_stays_when_the_oldest_ones_go(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "MOST_SAID", 3)
    job_id, app = order(send()), App()
    seen: dict[str, str] = {}
    for n in range(5):
        app.detail = f"Question {n}."
        jobs.advance(job_id, app)
        for event in show.events_of(jobs.find(LINE, job_id)):
            assert seen.setdefault(event.id, event.message) == event.message
    assert len(seen) == 6


@pytest.mark.parametrize(("status", "says"), [(422, "failed"), (503, "validating_files")])
def test_what_nobody_can_solve_ends_a_job_and_a_pause_does_not(status: int, says: str) -> None:
    job_id = order(send())
    jobs.advance(job_id, App(status))
    row = jobs.find(LINE, job_id)
    assert show.job_view(row).status == says
    assert row.waits is None


def test_nothing_stays_when_the_model_line_is_deleted() -> None:
    order(send())
    of_api = keeper.Keeper()
    assert {it.kind: it.count for it in of_api.holdings(LINE)} == {
        "files for tuning jobs": 1,
        "tuning jobs of scripts": 1,
    }
    digest = files.listed(LINE, after=None, limit=1, newest_first=True)[0][0].digest
    of_api.delete_line(LINE)
    assert of_api.holdings(LINE) == []
    assert settings_of(LINE).names == {}
    assert not artifacts.users(digest, project_id=CLAIMS_PROJECT_ID)
    assert registry.get(Projects).get_line(LINE)
