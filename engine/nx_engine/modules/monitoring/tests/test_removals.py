"""A removal from the request to the report (MON-9)."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from nx_engine.contracts.datasets import DatasetVersion, VersionInUseError, VersionState
from nx_engine.contracts.distill import DistillError, ForgottenTexts
from nx_engine.contracts.monitoring import AlertKind, RefreshState
from nx_engine.contracts.registry import Health, VersionStatus
from nx_engine.contracts.security import LOCAL_USER, Actor, DataKind, StillInUseError
from nx_engine.contracts.sources import Document
from nx_engine.core.db import Database
from nx_engine.fakes.distill import FakeDistill
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import (
    ARCHIVED_LINE_ID,
    CLAIMS_LINE_ID,
    CLAIMS_PROJECT_ID,
    FRAUD_LINE_ID,
)
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.fakes.training import sample_spec
from nx_engine.modules.monitoring.alerts import Alerts
from nx_engine.modules.monitoring.models import Base
from nx_engine.modules.monitoring.names import SpellingKind
from nx_engine.modules.monitoring.removal_data import TouchedKind
from nx_engine.modules.monitoring.removal_state import (
    LineChoice,
    LineDecision,
    Removal,
    RemovalNotValidError,
    RemovalOutcome,
    RemovalState,
    RemovalStateError,
)
from nx_engine.modules.monitoring.removals import RemovalParts, Removals

from . import keepers
from .estate import LETTER_LINES, PERSON, Estate
from .keepers import Keeper
from .support import FakeClock, World, lose_first_alert
from .test_refresh import Bench as Line

TAKE_OUT, KEEP, REPLACE = LineChoice.TAKE_OUT, LineChoice.KEEP, LineChoice.REPLACE
S = RemovalState


class NoRefresh:
    """In these tests nobody asks for a replacement."""


class NoCases:
    def __init__(self) -> None:
        self.forgotten: list[tuple[tuple[str, ...], str | None]] = []

    def forget(self, project_id: str, document_ids: object, name: object, *, actor: object) -> int:
        self.forgotten.append((tuple(document_ids), None if name is None else name.pattern))  # type: ignore[arg-type,attr-defined]
        return 0


class Teachers(FakeDistill):
    """A distillation whose prompts and answers hold some of the texts."""

    def __init__(self) -> None:
        super().__init__()
        self.texts = ForgottenTexts(prompts=0, answers=0)
        self.needs_texts = False

    def forget_texts(
        self,
        project_id: str,
        document_ids: Collection[str],
        name: re.Pattern[str] | None = None,
        *,
        reason: str,
        actor: Actor | None = None,
    ) -> ForgottenTexts:
        if self.needs_texts:
            raise DistillError(
                "The distillation “Sample” still works with these texts.",
                code="distill.run_needs_texts",
                status=409,
                next_step="Wait for its end, or cancel it.",
            )
        super().forget_texts(project_id, document_ids, name, reason=reason, actor=actor)
        gone, self.texts = self.texts, ForgottenTexts(prompts=0, answers=0)
        return gone


class KeptAnswers(FakeLlm):
    """Counts how often all kept answers went."""

    def __init__(self) -> None:
        super().__init__()
        self.times_forgotten = 0
        self.problem: Exception | None = None

    def forget_answers(self) -> int:
        if self.problem is not None:
            raise self.problem
        self.times_forgotten += 1
        return super().forget_answers()


class Office:
    """Somebody who handles removals, with the made-up workspace of `estate.py`."""

    def __init__(self, path: Path) -> None:
        self.database = Database(path)
        with self.database.engine.connect().execution_options(nx_write=True) as connection:
            Base.metadata.create_all(connection)
            connection.commit()
        self.estate = Estate()
        self.clock = FakeClock()
        self.events: list[str] = []
        self.cases = NoCases()
        self.distill: Teachers | None = Teachers()
        self.llm = KeptAnswers()
        self.alerts = Alerts(
            session=self.database.session,
            read_session=self.database.read_session,
            audit=self.estate.security.audit,
            publish=lambda topic, data: None,
            clock=self.clock,
        )
        self.removals = self.after_a_new_start()
        self.id = ""

    def after_a_new_start(self) -> Removals:
        estate = self.estate
        self.removals = Removals(
            RemovalParts(
                session=self.database.session,
                read_session=self.database.read_session,
                projects=estate.projects,
                data=estate.parts,
                training=estate.training,
                security=estate.security,
                audit=estate.security.audit,
                traces=estate.traces,
                publish=lambda topic, data: self.events.append(topic),
                clock=self.clock,
                as_the_app=nullcontext,
                refreshes=NoRefresh(),  # type: ignore[arg-type]
                test_cases=self.cases,  # type: ignore[arg-type]
                distill=lambda: self.distill,
                llm=self.llm,
            ),
            self.alerts,
        )
        return self.removals

    # What the user does

    def withdraw(self, *names: str, with_copies: bool = False) -> Removal:
        documents = [getattr(self.estate, it).id for it in names]
        started = self.removals.start_documents(
            CLAIMS_PROJECT_ID,
            documents,
            title="Request 12",
            request="By letter.",
            with_copies=with_copies,
            actor=LOCAL_USER,
        )
        self.id = started.about.id
        return started

    def forget(self, *names: str) -> Removal:
        started = self.removals.start_person(
            CLAIMS_PROJECT_ID, names, title="Request 13", request="", actor=LOCAL_USER
        )
        self.id = started.about.id
        return started

    def confirm(self, *spellings: str, without: tuple[str, ...] = ()) -> Removal:
        found = self.removals.spellings(self.id)
        documents = [
            id
            for it in found.suggested
            if it.spelling.text in spellings
            for id in it.spelling.documents
            if id not in without
        ]
        return self.removals.confirm(self.id, spellings, documents, actor=LOCAL_USER)

    def decide(self, **choices: LineChoice) -> Removal:
        until = self.clock.now + timedelta(days=30)
        now = self.now()
        return self.removals.decide(
            self.id,
            [
                LineDecision(
                    line_id=line_id, choice=choice, until=until if choice is KEEP else None
                )
                for line_id, choice in zip(
                    (CLAIMS_LINE_ID, FRAUD_LINE_ID),
                    (choices.get("claims"), choices.get("fraud")),
                    strict=True,
                )
                if choice is not None
            ],
            seen=now.searched_at,
            reason="The document was withdrawn.",
            actor=LOCAL_USER,
        )

    def add(self, name: str, *lines: str) -> Document:
        return self.estate.document(name, lines)

    # What the app does

    def tick(self, times: int = 1) -> Removal:
        for _ in range(times):
            self.removals.tick()
        return self.now()

    def later(self, **time: float) -> Removal:
        self.clock.go(**time)
        return self.tick()

    def now(self) -> Removal:
        return self.removals.get(self.id)

    def names(self, *outcomes: RemovalOutcome) -> set[str]:
        return {it.item.name for it in self.now().items if it.outcome in outcomes}

    def open_alerts(self) -> list[str]:
        found = self.alerts.list_alerts(line_id=None, only_open=True, limit=50)
        assert all(it.kind is AlertKind.REMOVAL_WAITS for it in found)
        return [it.detail for it in found]

    def actions(self) -> list[str]:
        return [
            it.action.removeprefix("monitoring.")
            for it in self.estate.security.audit.entries
            if it.object_type == "removal"
        ]


@pytest.fixture
def office(tmp_path: Path) -> Iterator[Office]:
    office = Office(tmp_path / "test.db")
    yield office
    office.database.close()


# A document


def test_nothing_is_deleted_before_somebody_has_decided(office: Office) -> None:
    started = office.withdraw("letter")
    assert started.about.state is S.SEARCHING
    plan = office.tick(3)
    assert plan.about.state is S.TO_DECIDE
    assert {it.outcome for it in plan.items} == {
        RemovalOutcome.OPEN,
        RemovalOutcome.GONE,
        RemovalOutcome.NOTED,
    }
    assert office.estate.sources.get_text(office.estate.letter.id).text
    assert office.estate.registry.live(CLAIMS_LINE_ID) is not None
    assert [(it.line_name, it.versions, it.can_replace) for it in plan.lines] == [
        (office.estate.projects.get_line(CLAIMS_LINE_ID).name, 4, True),
        (office.estate.projects.get_line(FRAUD_LINE_ID).name, 2, True),
    ]


def test_after_the_work_the_search_finds_nothing(office: Office) -> None:
    estate = office.estate
    claims = estate.claims_1.id
    estate.datasets.record_use(claims, user_kind="model", user_id="v1", user_name="Claims, v1")
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    done = office.tick()
    assert done.about.state is S.DONE
    assert done.report is not None
    assert done.report.is_clean
    certificates = {it.certificate_id for it in done.items if it.outcome is RemovalOutcome.DELETED}
    assert len(certificates) == 3, "one for each step: the models, the datasets, the documents"
    assert None not in certificates
    assert estate.sources.get_document(estate.letter.id).name == "Letter 4711.pdf"
    found = estate.data.find(estate.subject(estate.letter))
    assert {it.kind for it in found.items if not it.is_gone} == {TouchedKind.COPY}
    for version in (estate.v1, estate.v2, estate.v3, estate.v5, estate.s1, estate.s2):
        assert estate.registry.get(version.id).health is Health.DELETED
    for version in (estate.v4, estate.s3, estate.s4):
        assert estate.registry.get(version.id).health is not Health.DELETED
    assert set(estate.evaluation.sourced) == {"case-2", "case-3"}, "the blind case went too"
    assert estate.evaluation.versions_without_leak_texts >= {estate.v1.id, estate.s1.id}
    assert done.about.waits_for is None
    assert office.actions() == [
        "removal_started",
        "removal_decided",
        "removal_ended",
    ]


def test_several_modules_can_delete_parts_of_one_document(office: Office) -> None:
    retention, gone = office.estate.security.retention, set[str]()
    says = "3 of its passages."
    retention.register(Keeper("curation", DataKind.DOCUMENT, gone.add, lambda _: [says]))
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert gone == {office.estate.letter.id}
    assert (now.about.state, now.has_rest) == (S.WORKING, False)
    assert now.about.next_step == "The app looks again in a minute."
    done = office.later(minutes=1)
    assert done.about.state is S.DONE, "it does not wait forever"
    [letter] = [it for it in done.items if it.item.kind is TouchedKind.DOCUMENT]
    assert letter.outcome is RemovalOutcome.DELETED
    assert letter.left == (says,)
    assert done.report is not None
    assert not done.report.is_clean
    assert says in {it.why for it in done.report.stays}


def test_what_goes_a_little_later_is_not_in_the_report(office: Office) -> None:
    """The rows made from a document are still there when it goes, and a run lets go of the files
    of its version a moment later."""
    estate = office.estate

    def rows(document_id: str) -> list[str]:
        uses = estate.datasets.document_uses(document_id)
        return [f"{it.row_count} rows of {it.dataset_name}." for it in uses]

    before, seconds = office.clock.now, 30
    retention = estate.security.retention
    retention.register(Keeper("curation", DataKind.DOCUMENT, lambda _: None, rows))
    retention.register(
        Keeper(
            "training",
            DataKind.WEIGHTS,
            lambda _: None,
            lambda _: ["A file."] if office.clock.now < before + timedelta(seconds=seconds) else [],
        )
    )
    assert rows(estate.letter.id)
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    [letter] = [it for it in now.items if it.item.kind is TouchedKind.DOCUMENT]
    assert letter.left == ()
    assert {it.left for it in now.items if it.outcome is RemovalOutcome.DELETED} == {
        (),
        ("A file.",),
    }
    assert office.later(seconds=30).about.state is S.WORKING
    done = office.later(seconds=30)
    assert done.about.state is S.DONE
    assert done.report is not None
    assert done.report.is_clean


@pytest.mark.parametrize(
    ("says", "is_clean"),
    [
        ("28 of its rows are also in “Claims”, version 3, and stay there.", True),
        ("1 of its rows is also in “Claims”, version 3, and stay there.", True),
        ("The exported file “rows.jsonl” is still there.", False),
    ],
)
def test_the_other_rows_of_a_dataset_may_stay(office: Office, says: str, is_clean: bool) -> None:
    datasets = office.estate.datasets

    def delete(version_id: str) -> None:
        datasets.delete_version(version_id, although_in_use=True)

    office.estate.security.retention.register(
        Keeper("datasets", DataKind.DATASET, delete, lambda _: [says])
    )
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    office.tick()
    done = office.later(minutes=1)
    assert done.about.state is S.DONE
    assert done.report is not None
    assert done.report.is_clean is is_clean
    assert (says in " ".join(it.why for it in done.report.stays)) is not is_clean


def test_the_checkpoints_go_with_the_rows(office: Office) -> None:
    estate, gone = office.estate, set[str]()

    def learned(line_id: str, version: DatasetVersion) -> str:
        stage = sample_spec().stages[0]
        ref = stage.dataset.model_copy(update={"version_id": version.id})
        stage = stage.model_copy(update={"dataset": ref})
        spec = sample_spec().model_copy(update={"stages": (stage,)})
        return estate.training.launch(spec, project_id=CLAIMS_PROJECT_ID, line_id=line_id).id

    runs = [learned(CLAIMS_LINE_ID, estate.claims_1), learned(CLAIMS_LINE_ID, estate.claims_1)]
    learned(FRAUD_LINE_ID, estate.claims_1)  # this line stays
    estate.training.launch(sample_spec(), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    busy = {runs[0]}

    def delete(run_id: str) -> None:
        if run_id in busy:
            raise StillInUseError("The run is running. Cancel it first.")
        gone.add(run_id)

    estate.security.retention.register(Keeper("training", DataKind.CHECKPOINT, delete))
    office.withdraw("letter")
    plan = office.tick()
    [note] = [it for it in plan.notes if it.what == "Training runs"]
    assert note.why.startswith("3 training runs learned from these rows.")
    office.decide(claims=TAKE_OUT, fraud=KEEP)
    now = office.tick()
    assert gone == {runs[1]}
    [claims] = [it for it in now.items if it.item.id == estate.claims_1.id]
    assert (claims.outcome, claims.left) == (
        RemovalOutcome.LEFT,
        ("The run is running. Cancel it first.",),
    )
    busy.clear()
    office.removals.try_again(office.id, actor=LOCAL_USER)
    assert office.tick().about.state is S.ACCEPTED
    assert gone == set(runs)


def test_what_nobody_can_delete_is_said(office: Office) -> None:
    del office.estate.security.retention.keepers["sources"]
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.waits_for == "Still there: “Letter 4711.pdf”."
    [letter] = [it for it in now.items if it.item.kind is TouchedKind.DOCUMENT]
    assert letter.left == ("Nobody can delete this.",)


def test_people_can_go_on_with_a_clean_dataset(office: Office) -> None:
    estate = office.estate
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    office.tick()
    there = {(it.dataset_name, it.number): it for it in estate.datasets.list_versions()}
    assert set(there) == {("Rules", 1), ("Typed", 1), ("Claims", 3)}
    clean = there["Claims", 3]
    assert clean.state is VersionState.DRAFT, "no refresh trains with it before somebody wants it"
    questions = [row.messages[0].content for row in estate.datasets.iter_rows(clean.id)]
    assert questions == ["What does the tariff pay?", "Who gets a number?"]
    said = {it.item.name: it.detail for it in office.now().items}
    assert not said["“Claims”, version 1"], "a newer version takes its place"
    assert said["“Claims”, version 2"] == (
        "Version 3 is a draft with its rows without these. Freeze it before you train with it."
    )
    assert said["“Answers”, version 1"] == "No row would be left, so nothing takes its place."


def test_the_report_says_what_stays_and_until_when(office: Office) -> None:
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    report = office.tick().report
    assert report is not None
    stays = {it.what: it for it in report.stays}
    line = office.estate.projects.get_line(CLAIMS_LINE_ID).name
    assert stays[f"An exported copy of {line}, v2"].since is not None
    assert "Sample Dana exported it" in stays["An exported copy of “Claims”, version 1"].why
    assert stays["Backups"].why == office.estate.security.retention.backups().says
    assert "no content" in stays["Names and digests"].why
    assert "Letter 4711.pdf" not in stays
    assert report.deleted == 11


def test_an_exact_copy_at_another_place_goes_too(office: Office) -> None:
    copy = office.add("Copy of the letter.pdf", *LETTER_LINES)
    office.estate.also_at(office.estate.letter, copy)
    started = office.withdraw("letter", with_copies=True)
    names = {it.item.name for it in office.tick().items if it.item.kind is TouchedKind.DOCUMENT}
    assert names == {"Letter 4711.pdf", "Copy of the letter.pdf"}
    office.removals.cancel(started.about.id, reason="", actor=LOCAL_USER)
    office.withdraw("letter")
    names = {it.item.name for it in office.tick().items if it.item.kind is TouchedKind.DOCUMENT}
    assert names == {"Letter 4711.pdf"}


def test_a_stop_of_the_app_in_the_middle_loses_nothing(office: Office) -> None:
    datasets = office.estate.datasets
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)

    def stops(version_id: str, *, although_in_use: bool = False) -> None:
        raise KeyboardInterrupt

    datasets.delete_version, as_it_was = stops, datasets.delete_version  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        office.tick()
    datasets.delete_version = as_it_was  # type: ignore[method-assign]
    office.after_a_new_start()
    assert office.tick().about.state is S.DONE
    assert [it.number for it in datasets.list_versions() if it.dataset_name == "Claims"] == [3]


def test_what_cannot_be_deleted_is_named_and_a_person_ends_it(office: Office) -> None:
    datasets = office.estate.datasets
    claims = office.estate.claims_1
    office.withdraw("letter")
    office.tick()
    datasets.record_use(claims.id, user_kind="model", user_id="v1", user_name="Claims, v1")
    as_it_was = datasets.delete_version

    def refuses(version_id: str, *, although_in_use: bool = False) -> None:
        as_it_was(version_id)

    datasets.delete_version = refuses  # type: ignore[method-assign]
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.has_rest
    assert now.about.waits_for == "Still there: “Claims”, version 1."
    assert len(office.open_alerts()) == 1
    [left] = [it for it in now.items if it.outcome is RemovalOutcome.LEFT]
    assert left.item.id == claims.id
    assert "it is used by Claims, v1" in left.left[0]
    assert office.later(minutes=11).about.state is S.WORKING
    office.removals.try_again(office.id, actor=LOCAL_USER)
    assert office.tick().has_rest
    claims_now = [it.number for it in datasets.list_versions() if it.dataset_name == "Claims"]
    assert sorted(claims_now) == [1, 3], "trying again makes no second one"
    assert office.llm.times_forgotten == 0, "each round would clear them again"
    ended = office.removals.end_with_rest(office.id, reason="We wait for #11.", actor=LOCAL_USER)
    assert office.llm.times_forgotten == 1
    assert ended.about.state is S.DONE
    assert ended.report is not None
    assert not ended.report.is_clean
    assert "it is used by" in next(it.why for it in ended.report.stays if "Claims”" in it.what)
    assert office.open_alerts() == []
    with pytest.raises(VersionInUseError):
        datasets.delete_version(claims.id)


def test_a_test_that_still_runs_is_waited_for(office: Office) -> None:
    evaluation = office.estate.evaluation
    office.withdraw("letter")
    office.tick()
    evaluation.busy_test_sets = {CLAIMS_TEST_SET_ID}
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.state is S.WORKING
    assert "has not finished yet" in (now.about.waits_for or "")
    assert office.names(RemovalOutcome.DELETED) == set(), "the test cases come first"
    evaluation.busy_test_sets = set()
    assert office.later(minutes=11).about.state is S.DONE


def test_an_error_of_the_database_is_in_the_log(
    office: Office, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It has an empty `detail`, so it once looked like an error that explains itself."""

    def broken(*args: object, **more: object) -> None:
        raise OperationalError("Sample statement", {}, Exception("Sample: a syntax error"))

    office.withdraw("letter")
    office.tick()
    monkeypatch.setattr(office.estate.evaluation, "delete_cases", broken)
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.waits_for == "The app had an error. The log has more."
    assert "Sample: a syntax error" in caplog.text


# Prompts for teachers, and their answers


def test_prompts_and_answers_of_teachers_go_too(office: Office) -> None:
    office.withdraw("letter")
    office.tick(3)
    assert office.distill is not None
    office.distill.texts = ForgottenTexts(prompts=1, answers=1200)
    office.distill.needs_texts = True
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.state is S.WORKING
    assert now.about.waits_for == "The distillation “Sample” still works with these texts."
    assert now.about.next_step == "Wait for its end, or cancel it."
    assert len(office.open_alerts()) == 1
    assert RemovalOutcome.DELETED not in {it.outcome for it in now.items}

    office.distill.needs_texts = False
    now = office.later(minutes=11)
    assert now.about.state is S.DONE
    [texts] = [it for it in now.items if it.item.kind is TouchedKind.PROMPTS]
    assert texts.outcome is RemovalOutcome.CHANGED
    assert texts.detail == "The text of 1 prompt and 1,200 answers was deleted."
    assert {call[1:] for call in office.distill.forgotten} == {
        ((office.estate.letter.id,), None),
    }
    assert now.report is not None
    assert now.report.is_clean


def test_the_texts_of_a_teacher_are_counted_over_several_rounds(office: Office) -> None:
    datasets = office.estate.datasets
    office.withdraw("letter")
    office.tick(3)
    assert office.distill is not None
    office.distill.texts = ForgottenTexts(prompts=2, answers=4)
    as_it_was = datasets.delete_version

    def refuses(version_id: str, *, although_in_use: bool = False) -> None:
        raise VersionInUseError("It is used by a sample.", next_step="Wait.")

    datasets.delete_version = refuses  # type: ignore[method-assign]
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    assert office.tick().has_rest
    datasets.delete_version = as_it_was  # type: ignore[method-assign]
    office.distill.texts = ForgottenTexts(prompts=1, answers=0)
    now = office.later(minutes=11)
    [texts] = [it for it in now.items if it.item.kind is TouchedKind.PROMPTS]
    assert texts.detail == "The text of 3 prompts and 4 answers was deleted."


def test_an_app_without_distillation_can_remove(office: Office) -> None:
    office.distill = None
    office.withdraw("letter")
    office.tick(3)
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    assert office.tick().about.state is S.DONE


# Kept answers of models


def test_a_crash_before_the_alert(office: Office) -> None:
    """What a removal waits for is said once. A stop at that moment must not hide it."""
    office.estate.security.retention.holds[office.estate.letter.id] = CLAIMS_PROJECT_ID
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    lost = lose_first_alert(office.alerts, AlertKind.REMOVAL_WAITS)
    with pytest.raises(OSError, match="stopped"):
        office.tick()
    assert office.open_alerts() == []
    now = office.tick()
    assert "A legal hold protects this" in (now.about.waits_for or "")
    assert office.open_alerts() == lost


def test_a_crash_before_it_asks_again(office: Office) -> None:
    office.forget(PERSON)
    office.tick()
    office.confirm("Anna Müller")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    office.add("Second letter.pdf", "Anna Müller writes again.")
    lost = lose_first_alert(office.alerts, AlertKind.REMOVAL_WAITS)
    with pytest.raises(OSError, match="stopped"):
        office.tick()
    assert office.now().about.state is S.WORKING
    assert office.tick().about.state is S.TO_CONFIRM
    assert office.open_alerts() == lost


def test_kept_answers_go_at_the_end(office: Office) -> None:
    office.withdraw("letter")
    office.tick(3)
    assert office.llm.times_forgotten == 0
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    office.llm.problem = OperationalError("DELETE", {}, Exception("Sample: the disk is full"))
    now = office.tick()
    assert now.about.state is S.WORKING
    assert now.about.waits_for == "The app had an error. The log has more."
    assert len(office.open_alerts()) == 1
    office.llm.problem = None
    assert office.later(minutes=11).about.state is S.DONE
    assert office.llm.times_forgotten == 1


def test_an_accepted_risk_keeps_the_answers(office: Office) -> None:
    office.withdraw("letter")
    office.tick(3)
    until = office.clock.now + timedelta(days=30)
    office.removals.accept_risk(office.id, until=until, reason="A sample.", actor=LOCAL_USER)
    assert office.tick().about.state is S.ACCEPTED
    assert office.llm.times_forgotten == 0


# A legal hold


def test_a_legal_hold_stops_everything_and_shows_the_conflict(office: Office) -> None:
    estate = office.estate
    estate.security.retention.holds[estate.letter.id] = CLAIMS_PROJECT_ID
    office.withdraw("letter")
    plan = office.tick()
    [document] = [it for it in plan.items if it.item.kind is TouchedKind.DOCUMENT]
    assert document.item.held == "A legal hold protects this, so nobody can delete it."
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.state is S.WORKING
    assert "“Letter 4711.pdf”: A legal hold protects this" in (now.about.waits_for or "")
    assert not now.has_rest
    assert office.names(RemovalOutcome.DELETED, RemovalOutcome.CHANGED) == set()
    assert estate.registry.live(CLAIMS_LINE_ID) is not None
    assert len(office.open_alerts()) == 1
    estate.security.retention.holds.clear()
    assert office.tick().about.state is S.WORKING  # it looks again after some time
    assert office.later(minutes=11).about.state is S.DONE
    assert office.open_alerts() == []


# A person


def test_the_user_confirms_the_spellings(office: Office) -> None:
    office.forget(PERSON)
    now = office.tick()
    assert now.about.state is S.TO_CONFIRM
    found = office.removals.spellings(office.id)
    assert {it.spelling.text: it.is_likely for it in found.suggested} == {
        "Anna Müller": True,
        "Müller, Anna": True,
        "A. Müller": False,
        "Müller": False,
    }
    assert {it.spelling.kind for it in found.suggested if not it.is_likely} == {
        SpellingKind.INITIAL,
        SpellingKind.ALONE,
    }
    assert {it.name for it in found.documents} == {"Letter 4711.pdf", "Handbook.pdf"}
    office.confirm("Anna Müller", "Müller, Anna")
    plan = office.tick()
    assert plan.about.state is S.TO_DECIDE
    documents = {it.item.name for it in plan.items if it.item.kind is TouchedKind.DOCUMENT}
    assert documents == {"Letter 4711.pdf"}
    datasets = {it.item.name for it in plan.items if it.item.kind is TouchedKind.DATASET}
    assert "“Typed”, version 1" in datasets
    assert "“Rules”, version 1" not in datasets


def test_a_document_that_stays_is_in_the_report(office: Office) -> None:
    office.forget(PERSON)
    office.tick()
    office.confirm("A. Müller", without=(office.estate.handbook.id,))
    assert office.tick().items == () or office.now().about.state is S.TO_DECIDE
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    done = office.tick()
    assert done.about.state is S.DONE, done.about
    assert done.report is not None
    stays = {it.what: it.why for it in done.report.stays}
    assert stays["Handbook.pdf"] == (
        "The name is in it, and somebody decided that this document stays."
    )
    assert office.estate.sources.get_text(office.estate.handbook.id).text


def test_the_name_is_forgotten_at_the_end(office: Office) -> None:
    office.add("Mail_Anna_Müller.pdf", "Anna Müller asks again.")
    office.forget(PERSON)
    office.tick()
    office.confirm("Anna Müller", "Müller, Anna", "Müller")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    assert office.tick().about.state is S.DONE
    with office.database.engine.connect() as connection:
        for table in Base.metadata.sorted_tables:
            for row in connection.execute(table.select()):
                assert "Müller" not in str(row), table.name
    for entry in office.estate.security.audit.entries:
        assert "Müller" not in str(entry), entry.action
    assert "Mail ….pdf" in office.names(RemovalOutcome.DELETED)
    documents = [
        office.estate.sources.get_document(it.item.id)
        for it in office.now().items
        if it.item.kind is TouchedKind.DOCUMENT
    ]
    assert {it.name for it in documents} == {"Removed document"}
    assert not any("Müller" in str(it) for it in documents)
    report = office.now().report
    assert report is not None
    assert any("The list of documents says “Removed document”." in it.why for it in report.stays)


def test_a_name_that_is_nowhere_ends_at_once(office: Office) -> None:
    office.forget("Sample Nobody")
    now = office.tick()
    assert now.about.state is S.DONE
    assert now.end_reason == "The app found these names nowhere in the project."
    assert office.llm.times_forgotten == 1, "nobody can search them, so the name can be there"
    assert now.report is not None
    assert now.report.is_clean
    [stay] = now.report.stays
    assert stay.what == "Prompts and answers of distillations"
    assert "were not searched for the name" in stay.why


def test_new_documents_with_the_name_are_asked_about(office: Office) -> None:
    office.forget(PERSON)
    office.tick()
    office.confirm("Anna Müller")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    new = office.add("Second letter.pdf", "Anna Müller writes again.")
    now = office.tick()
    assert now.about.state is S.TO_CONFIRM
    assert now.about.waits_for == "New documents name this person, too."
    assert not now.can_cancel
    assert [it.id for it in office.removals.spellings(office.id).documents] == [new.id]
    office.removals.confirm(office.id, ["Anna Müller"], [new.id], actor=LOCAL_USER)
    assert office.tick().about.state is S.TO_DECIDE
    office.decide()
    assert office.tick().about.state is S.DONE
    assert {"Letter 4711.pdf", "Second letter.pdf"} <= office.names(RemovalOutcome.DELETED)


# The decision


def test_each_model_line_needs_a_choice_with_a_reason(office: Office) -> None:
    office.withdraw("letter")
    seen = office.tick().searched_at
    with pytest.raises(RemovalNotValidError, match="Nobody has decided about"):
        office.decide(claims=TAKE_OUT)
    both = [LineDecision(line_id=it, choice=TAKE_OUT) for it in (CLAIMS_LINE_ID, FRAUD_LINE_ID)]
    with pytest.raises(RemovalNotValidError, match="reason"):
        office.removals.decide(office.id, both, seen=seen, reason=" ", actor=LOCAL_USER)
    with pytest.raises(RemovalStateError, match="searched again"):
        office.removals.decide(office.id, both, seen=None, reason="Yes.", actor=LOCAL_USER)
    assert office.now().about.state is S.TO_DECIDE


def test_only_what_is_live_can_be_replaced(office: Office) -> None:
    registry = office.estate.registry
    registry.versions[office.estate.v2.id] = replace(office.estate.v2, status=VersionStatus.RETIRED)
    office.withdraw("letter")
    assert [it.can_replace for it in office.tick().lines] == [False, True]
    with pytest.raises(RemovalNotValidError, match="nothing to replace"):
        office.decide(claims=REPLACE, fraud=TAKE_OUT)


@pytest.mark.parametrize("days", [-1, 0, 400])
def test_an_accepted_risk_has_an_end_date_within_a_year(office: Office, days: int) -> None:
    office.withdraw("letter")
    office.tick()
    until = office.clock.now + timedelta(days=days)
    with pytest.raises(RemovalNotValidError, match="at most one year"):
        office.removals.accept_risk(office.id, until=until, reason="Yes.", actor=LOCAL_USER)


def test_the_risk_is_accepted_and_nothing_changes(office: Office) -> None:
    office.withdraw("letter")
    office.tick()
    until = office.clock.now + timedelta(days=90)
    now = office.removals.accept_risk(
        office.id, until=until, reason="The contract ends in March.", actor=LOCAL_USER
    )
    assert (now.about.state, now.about.risk_until) == (S.ACCEPTED, until)
    assert (now.decided_by, now.decision_reason) == (LOCAL_USER.name, "The contract ends in March.")
    assert office.names(RemovalOutcome.OPEN) == set()
    assert now.report is not None
    assert now.report.deleted == 0
    assert {it.until for it in now.report.stays if "accepted the risk" in it.why} == {until}
    assert office.estate.registry.live(CLAIMS_LINE_ID) is not None
    assert office.later(days=89).about.state is S.ACCEPTED
    now = office.later(days=2)
    assert now.about.state is S.TO_DECIDE
    assert now.about.waits_for == "The day until which somebody accepted the risk has passed."
    assert len(office.open_alerts()) == 1
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    assert office.open_alerts() == []
    assert office.tick().about.state is S.DONE


def test_one_model_line_stays_for_a_while(office: Office) -> None:
    estate = office.estate
    office.forget(PERSON)
    office.tick()
    office.confirm("Anna Müller")
    office.tick()
    office.decide(claims=KEEP, fraud=TAKE_OUT)
    now = office.tick()
    assert now.about.state is S.ACCEPTED
    assert estate.registry.get(estate.v2.id).health is not Health.DELETED
    assert estate.registry.get(estate.s1.id).health is Health.DELETED
    assert now.report is not None
    stays = [it for it in now.report.stays if "accepted" in it.why]
    assert {it.until for it in stays} == {now.about.risk_until}
    line = estate.projects.get_line(CLAIMS_LINE_ID).name
    assert {f"{line}, v{number}" for number in (1, 2, 3, 5)} == {it.what for it in stays}
    # The rows are gone, and the app still knows which versions learned from them.
    now = office.later(days=31)
    assert now.about.state is S.TO_DECIDE
    office.removals.search_again(office.id, actor=LOCAL_USER)
    assert [it.versions for it in office.tick().lines] == [4]
    office.decide(claims=TAKE_OUT)
    assert office.tick().about.state is S.DONE
    assert estate.registry.get(estate.v2.id).health is Health.DELETED


def test_it_can_be_cancelled_until_something_is_deleted(office: Office) -> None:
    office.forget(PERSON)
    office.tick()
    now = office.removals.cancel(office.id, reason="It was a mistake.", actor=LOCAL_USER)
    assert now.about.state is S.CANCELLED
    assert now.end_reason == f"{LOCAL_USER.name} cancelled it. It was a mistake."
    assert office.removals.spellings(office.id).suggested == ()
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=TAKE_OUT)
    with pytest.raises(RemovalStateError, match="deleted already"):
        office.removals.cancel(office.id, reason="", actor=LOCAL_USER)


def test_a_version_that_came_later_needs_a_decision(office: Office) -> None:
    estate = office.estate
    office.withdraw("letter")
    office.tick()
    office.decide(claims=TAKE_OUT, fraud=KEEP)
    late = estate.version("late", estate.claims_1, line_id=ARCHIVED_LINE_ID)
    now = office.tick()
    assert now.about.state is S.TO_DECIDE
    assert "more affected versions" in (now.about.waits_for or "")
    assert late.line_id in {it.line_id for it in now.lines}


def test_a_search_that_fails_says_so(office: Office) -> None:
    office.withdraw("letter")
    datasets = office.estate.datasets
    as_it_was = datasets.list_versions

    def breaks(**_: object) -> None:
        raise OSError("sample")

    datasets.list_versions = breaks  # type: ignore[method-assign,assignment]
    now = office.tick()
    assert now.about.state is S.TO_DECIDE
    assert now.about.waits_for == "The search failed. The app had an error. The log has more."
    assert now.searched_at is None
    datasets.list_versions = as_it_was  # type: ignore[method-assign]
    with pytest.raises(RemovalStateError, match="search failed"):
        office.decide()
    office.removals.search_again(office.id, actor=LOCAL_USER)
    assert office.tick().searched_at is not None


def test_documents_of_another_project_are_refused(office: Office) -> None:
    with pytest.raises(RemovalNotValidError, match="not in this project"):
        office.removals.start_documents(
            CLAIMS_PROJECT_ID,
            ["01900000-0000-7000-8041-000000000099"],
            title="Sample",
            request="",
            with_copies=False,
            actor=LOCAL_USER,
        )
    with pytest.raises(RemovalNotValidError, match="at least 3 letters"):
        office.forget("A")


def test_a_line_or_a_project_can_be_deleted(office: Office) -> None:
    office.withdraw("letter")
    office.tick()
    office.decide(claims=KEEP, fraud=KEEP)
    with office.database.session() as session:
        office.removals.forget_line(session, FRAUD_LINE_ID)
    assert [it.line_id for it in office.now().lines] == [CLAIMS_LINE_ID]
    office.removals.delete_project(CLAIMS_PROJECT_ID)
    assert office.removals.list_all() == []


# A replacement comes first


class Bench(Line):
    """The real refresh does the replacement here."""

    def __init__(self, world: World) -> None:
        super().__init__(world)
        keepers.register(
            world.security, self.library.sources, self.library.datasets, world.registry
        )
        self.removals = world.service.removals
        self.id = ""

    def withdraw(self, number: int) -> Removal:
        self.id = self.removals.start_documents(
            CLAIMS_PROJECT_ID,
            [self.library.id_of(number)],
            title="Request 12",
            request="",
            with_copies=False,
            actor=LOCAL_USER,
        ).about.id
        return self.look()

    def look(self) -> Removal:
        self.removals.tick()
        return self.removals.get(self.id)

    def replace(self) -> Removal:
        plan = self.removals.get(self.id)
        self.removals.decide(
            self.id,
            [
                LineDecision(line_id=it.line_id, choice=REPLACE if it.can_replace else TAKE_OUT)
                for it in plan.lines
            ],
            seen=plan.searched_at,
            reason="The guide was withdrawn.",
            actor=LOCAL_USER,
        )
        return self.look()

    def cut(self) -> None:
        """Somebody cuts the documents that are left. Until then the old passages are there."""
        self.library.cut()

    def events(self) -> None:
        """As `start()` of the module joins them."""
        self.removals.look_again()


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    world = World(tmp_path / "test.db")
    yield Bench(world)
    world.database.close()


def test_the_new_version_is_live_before_the_old_one_goes(bench: Bench) -> None:
    registry = bench.world.registry
    plan = bench.withdraw(5)
    assert [it.can_replace for it in plan.lines] == [True]
    now = bench.replace()
    assert now.about.state is S.WORKING
    assert bench.library.sources.get_document(bench.library.id_of(5)).state != "ready"
    assert bench.now().id == now.lines[0].refresh_id
    bench.tick()
    assert "Sample guide 5.pdf" not in bench.rows()
    assert sum(bench.rows().values()) == 100, "nothing that the old version did not learn"
    assert bench.school.started[-1].spec.start_from is None
    assert registry.get(LIVE_VERSION_ID).health is not Health.DELETED
    bench.train()
    bench.test()
    assert bench.now().state is RefreshState.CANDIDATE
    bench.events()
    now = bench.look()
    assert "is ready. The old ones go when it is live." in (now.about.waits_for or "")
    assert [it.kind for it in bench.world.alerts()] == [AlertKind.REMOVAL_WAITS]
    new = bench.now().version_id or ""
    registry.allow(new)
    registry.set_status(new, VersionStatus.LIVE, reason="It is clean.", replaces=LIVE_VERSION_ID)
    bench.events()
    now = bench.look()
    assert registry.get(LIVE_VERSION_ID).health is Health.DELETED
    assert now.about.waits_for == "Still there: “Sample guide 5.pdf”."
    assert "10 passages of it can still be found in Curation." in [
        says for it in now.items for says in it.left
    ]
    bench.cut()
    bench.removals.try_again(bench.id, actor=LOCAL_USER)
    done = bench.look()
    assert done.about.state is S.DONE, done.about
    live = registry.live(CLAIMS_LINE_ID)
    assert live is not None
    assert (live.id, live.health) == (new, Health.OK)
    assert not any(
        "guide 5." in it.document_name
        for version in bench.library.datasets.list_versions()
        for row in bench.library.datasets.iter_rows(version.id)
        for it in row.citations
    )
    assert bench.world.alerts() == []


def test_a_replacement_that_fails_leaves_the_choice_to_a_person(bench: Bench) -> None:
    bench.withdraw(5)
    bench.replace()
    bench.service.cancel(bench.now().id, reason="Not now.", actor=LOCAL_USER)
    bench.events()
    now = bench.look()
    assert "There is no new version of" in (now.about.waits_for or "")
    assert now.about.next_step == "Try again, or choose another way for this model line."
    first = now.lines[0].refresh_id
    bench.removals.try_again(bench.id, actor=LOCAL_USER)
    assert bench.look().lines[0].refresh_id not in (None, first)
    bench.service.cancel(bench.now().id, reason="Not now.", actor=LOCAL_USER)
    bench.removals.choose_again(
        bench.id,
        LineDecision(line_id=CLAIMS_LINE_ID, choice=TAKE_OUT),
        reason="Nobody uses it at the weekend.",
        actor=LOCAL_USER,
    )
    bench.cut()
    assert bench.look().about.state is S.DONE
    assert bench.world.registry.get(LIVE_VERSION_ID).health is Health.DELETED


def test_it_waits_for_a_refresh_that_runs_already(bench: Bench) -> None:
    bench.change_and_write()
    bench.start()
    bench.withdraw(5)
    now = bench.replace()
    assert "Another refresh of" in (now.about.waits_for or "")
    assert bench.world.alerts() == [], "it goes on by itself"
    bench.service.cancel(bench.now().id, reason="The removal comes first.", actor=LOCAL_USER)
    bench.events()
    now = bench.look()
    assert now.lines[0].refresh_id == bench.now().id


def test_the_next_refresh_works_when_the_old_rows_are_gone(bench: Bench) -> None:
    """The risk was accepted for the model line, and its dataset was deleted."""
    plan = bench.withdraw(5)
    until = bench.world.clock.now + timedelta(days=30)
    bench.removals.decide(
        bench.id,
        [LineDecision(line_id=it.line_id, choice=KEEP, until=until) for it in plan.lines],
        seen=plan.searched_at,
        reason="The replacement comes in January.",
        actor=LOCAL_USER,
    )
    bench.look()
    bench.cut()
    bench.removals.try_again(bench.id, actor=LOCAL_USER)
    assert bench.look().about.state is S.ACCEPTED
    versions = bench.library.datasets.versions
    later = bench.world.registry.get(LIVE_VERSION_ID).registered_at + timedelta(days=1)
    for id, it in list(versions.items()):
        if it.number > 1:  # the stand-in has no clock
            versions[id] = replace(it, frozen_at=later)
    bench.start(from_the_start=True)
    assert "Sample guide 5.pdf" not in bench.rows()
    assert len(bench.rows()) == 10
    assert sum(bench.rows().values()) == 100, "only what the version had learned, without guide 5"
