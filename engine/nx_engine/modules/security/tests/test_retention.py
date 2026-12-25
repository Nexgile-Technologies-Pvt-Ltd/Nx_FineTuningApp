"""Time limits, legal holds and the certificate of deletion: #197, ADM-10.

The clock runs as fast as a test wants. The documents, datasets and rules are made up."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import Datasets, VersionNotFoundError
from nx_engine.contracts.projects import LineAction, ProjectNotFoundError, Projects
from nx_engine.contracts.security import (
    THE_APP,
    AuditFilter,
    AuditHead,
    BackupsHold,
    DataKind,
    Keeper,
    StillInUseError,
    StoredItem,
    UnderHoldError,
)
from nx_engine.contracts.sources import Document, DocumentState, Sources, TextNotAvailableError
from nx_engine.core import backup_watch, db, registry
from nx_engine.core.backup_place import BackupsOffError
from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID, FakeDatasets
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.security.audit import service as audit_module
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import AuditRow, DeletedItemRow
from nx_engine.modules.security.retention import backups, guard
from nx_engine.modules.security.retention.holds import Blocks
from nx_engine.modules.security.retention.limits import TITLES, WAIT
from nx_engine.modules.security.retention.questions import ASK_AGAIN, Choice
from nx_engine.modules.security.retention.service import RetentionService
from nx_engine.modules.security.service import SecurityService, for_workspace

API = "/api/v1/security/retention"
CLAIMS, SERVICE = CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID
WHY = "Rule 7 of our own policy"
NOON = datetime(2026, 12, 25, 12, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.moment = NOON

    def __call__(self) -> datetime:
        return self.moment

    def go_on(self, days: float) -> None:
        self.moment += timedelta(days=days)


class Store:
    """A module that stores made-up data of every kind, and lets a time limit end it."""

    module = "sample"

    def __init__(self, *kinds: DataKind) -> None:
        self.kinds: Sequence[DataKind] = kinds or tuple(DataKind)
        self.items: dict[str, StoredItem] = {}
        self.files: set[str] = set()
        self.index: set[str] = set()
        self.needed: dict[str, str] = {}
        """What still needs an item, by the ID of the item."""
        self.calls: list[str] = []
        self.before: Callable[[StoredItem], None] = lambda _: None

    def put(self, kind: DataKind, name: str, at: datetime, project_id: str | None = CLAIMS) -> str:
        item = StoredItem(
            kind=kind, id=new_id(), name=name, project_id=project_id, since=at,
            digest=hashlib.sha256(name.encode()).hexdigest(),
        )  # fmt: skip
        self.items[item.id] = item
        self.files.add(item.id)
        self.index.add(item.id)
        return item.id

    def names(self) -> list[str]:
        return sorted(it.name for it in self.items.values())

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterable[StoredItem]:
        for item in list(self.items.values()):
            if (item.kind, item.project_id) == (kind, project_id) and item.since < moment:
                yield item

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        self.calls.append(item.name)
        if item.id in self.needed and not although_in_use:
            raise StillInUseError(f"“{item.name}” is used by {self.needed[item.id]}.")
        self.index.discard(item.id)
        self.before(item)
        self.files.discard(item.id)
        self.items.pop(item.id, None)

    def left_of(self, item: StoredItem) -> Sequence[str]:
        return [
            f"The {what} of the item."
            for what, found in (("row", self.items), ("file", self.files), ("index", self.index))
            if item.id in found
        ]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The documents of these tests are made up. `test_deleted_for_real.py` works with the real modules."""
    return replace(settings, disable_modules=settings.disable_modules | {"sources", "datasets"})


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(audit_module, "utc_now", clock)
    monkeypatch.setattr(guard, "utc_now", clock)
    return clock


@pytest.fixture
def security(client: TestClient, clock: Clock) -> SecurityService:
    """The time limits of this engine, with the clock of the test."""
    security = for_workspace()
    begin_again(security, clock)
    return security


def begin_again(security: SecurityService, clock: Clock, *keepers: Keeper) -> RetentionService:
    """What a start of the engine does."""
    known = security.retention
    security.retention = retention = RetentionService(
        known._sessions, security.audit, security.alerts, security.log_export.safe_to_remove, clock
    )
    for keeper in keepers:
        retention.register(keeper)
    registry.get(Projects).register(Blocks(retention.holds, retention.forget_project))
    return retention


@pytest.fixture
def retention(security: SecurityService) -> RetentionService:
    return security.retention


@pytest.fixture
def store(retention: RetentionService) -> Store:
    """A module with data of every kind. No other module takes part."""
    retention._keepers.clear()
    store = Store()
    retention.register(store)
    return store


@pytest.fixture
def documents(retention: RetentionService) -> list[Document]:
    """Three documents in "Claims": two that the sample datasets cite."""
    sources = registry.get(Sources)
    assert isinstance(sources, FakeSources)
    sources._versions.clear()
    made = [
        sources.add(
            f"Letter {n}.pdf", [Line(f"Made-up letter {n}")], project_id=CLAIMS,
            document_id=f"01900000-0000-7000-8001-{n:012d}",
        )
        for n in (1, 2, 900)
    ]  # fmt: skip
    return made


def limit(
    retention: RetentionService, days: int, kind: DataKind = DataKind.TRACE, **more: Any
) -> Any:
    project_id, is_law = more.get("project_id"), more.get("is_law", False)
    return retention.set_limit(kind, project_id, days, is_law=is_law, why=more.get("why", WHY))


def names_in(retention: RetentionService, round_id: str | None) -> list[str]:
    assert round_id is not None
    return sorted(it.name for it in retention.items(round_id) if it.state == "deleted")


# -- each kind of data goes when its time is over ------------------------------------------------------ #


def test_every_kind_of_data_goes_on_its_day_and_nothing_is_found_afterwards(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    start = clock()
    days = {kind: 90 + 10 * number for number, kind in enumerate(DataKind)}
    for kind, count in days.items():
        limit(retention, count, kind)
        store.put(kind, f"old {kind}", start)
        store.put(kind, f"new {kind}", start + timedelta(days=300))
    store.put(DataKind.LOG, "old log of no project", start, None)
    gone = list[str]()
    for kind, count in days.items():
        clock.moment = start + timedelta(days=count)
        assert retention.run() is None, "its last day is not over"
        clock.go_on(1)
        found = names_in(retention, retention.run())
        assert found == [f"old {kind}", *(["old log of no project"] if kind == "log" else [])]
        gone += found
    assert store.names() == sorted(f"new {kind}" for kind in DataKind)
    assert len(store.files) == len(store.index) == len(store.items) == len(DataKind)
    listed = [it for one in retention.deletions() for it in retention.items(one.id)]
    assert sorted(it.name for it in listed) == sorted(gone)
    assert all(it.left == [] and it.problem is None for it in listed)


def test_data_without_a_rule_stays(retention: RetentionService, store: Store, clock: Clock) -> None:
    store.put(DataKind.TRACE, "claims", NOON)
    store.put(DataKind.TRACE, "service", NOON, SERVICE)
    store.put(DataKind.DATASET, "a dataset", NOON)
    store.put(DataKind.TRACE, "of no project", NOON, None)
    clock.go_on(30_000)
    assert retention.run() is None
    limit(retention, 30, project_id=CLAIMS)
    clock.go_on(8)
    assert names_in(retention, retention.run()) == ["claims"]
    assert store.names() == ["a dataset", "of no project", "service"]


def test_the_originals_of_documents(
    retention: RetentionService, documents: list[Document], clock: Clock
) -> None:
    sources = registry.get(Sources)
    first, second, _ = sorted(documents, key=lambda it: it.last_seen_at)
    limit(retention, 400, DataKind.DOCUMENT)
    clock.moment = second.last_seen_at + timedelta(days=400)
    round_id = retention.run()
    assert names_in(retention, round_id) == [first.name], "the second one was seen later"
    assert sources.get_document(first.id).state is DocumentState.EXCLUDED
    with pytest.raises(TextNotAvailableError):
        sources.get_text(first.id, allow_unchecked=True)
    assert sources.get_text(second.id).text
    clock.go_on(0.01)
    assert names_in(retention, retention.run()) == [second.name]


def test_a_document_that_comes_back_is_deleted_again(
    retention: RetentionService, documents: list[Document], clock: Clock
) -> None:
    limit(retention, 1, DataKind.DOCUMENT)
    clock.go_on(400)
    assert len(names_in(retention, retention.run())) == 3
    clock.go_on(1)
    assert retention.run() is None, "a second round has nothing to do"
    sources = registry.get(Sources)
    assert isinstance(sources, FakeSources)
    again = sources.add(
        "Letter 1.pdf", [Line("Another text")], project_id=CLAIMS, document_id=documents[0].id
    )
    clock.go_on(1)
    (item,) = retention.items(str(retention.run()))
    assert (item.id, item.content_digest) == (again.id, again.digest)


def test_the_certificate_says_what_is_left_elsewhere(
    retention: RetentionService, documents: list[Document], clock: Clock
) -> None:
    limit(retention, 1, DataKind.DOCUMENT)
    clock.go_on(400)
    items = {it.id: it.left for it in retention.items(str(retention.run()))}
    cited, _, alone = documents
    assert items[alone.id] == []
    assert (
        "10 rows in version 1 of the dataset “Sample: Claims questions”, which has a time limit of "
        "its own."
    ) in items[cited.id]
    assert retention.deletions()[0].with_rest == 2


def test_curation_can_bring_a_keeper_for_the_passages(
    retention: RetentionService, documents: list[Document], clock: Clock
) -> None:
    """Two modules then delete the same document, each its own part."""
    passages = Store(DataKind.DOCUMENT)
    passages.module = "curation"
    for it in documents:
        passages.items[it.id] = StoredItem(
            kind=DataKind.DOCUMENT, id=it.id, name=it.name, project_id=CLAIMS,
            since=it.last_seen_at, digest=it.digest,
        )  # fmt: skip
    retention.register(passages)
    limit(retention, 1, DataKind.DOCUMENT)
    clock.go_on(400)
    items = retention.items(str(retention.run()))
    assert sorted((it.module, it.id) for it in items) == sorted(
        (module, it.id) for module in ("curation", "sources") for it in documents
    )
    assert next(it.left for it in items if it.id == documents[2].id) == []
    assert passages.items == {}


def test_a_search_that_fails_is_no_proof(
    retention: RetentionService, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit(retention, 1, DataKind.DATASET)
    clock.go_on(400)
    datasets = registry.get(Datasets)
    known = datasets.get_version
    deleted = set[str]()
    monkeypatch.setattr(datasets, "delete_version", deleted.add)

    def broken(version_id: str) -> Any:
        if version_id in deleted:
            raise OSError("no such disk")
        return known(version_id)

    monkeypatch.setattr(datasets, "get_version", broken)
    items = retention.items(str(retention.run()))
    assert items
    assert all("could not look for its rows" in it.left[0] for it in items)


# -- corner case: a dataset is used by a live model ----------------------------------------------------- #


def test_a_dataset_that_a_live_model_uses_waits_for_a_person(
    retention: RetentionService, clock: Clock
) -> None:
    datasets = registry.get(Datasets)
    assert isinstance(datasets, FakeDatasets)
    datasets.record_use(CHAT_VERSION_ID, user_kind="run", user_id=new_id(), user_name="run 14")
    limit(retention, 1, DataKind.DATASET, project_id=CLAIMS)
    clock.go_on(400)
    round_id = retention.run()
    assert CHAT_VERSION_ID not in {it.id for it in retention.items(str(round_id))}
    question = next(it for it in retention.questions.all() if it.object_id == CHAT_VERSION_ID)
    assert "is used by run 14" in question.reason
    assert "answers requests now" in question.reason
    assert question.is_open(clock())
    assert datasets.get_version(CHAT_VERSION_ID)
    with pytest.raises(VersionNotFoundError):
        datasets.get_version(PREFERENCE_VERSION_ID)

    # `datasets` never deletes a version in use. So the certificate says that it is still there.
    retention.questions.decide(question.id, Choice.DELETE, "The model goes next week")
    clock.go_on(1)
    failed = retention.items(str(retention.run()))
    assert [(it.id, it.state) for it in failed] == [(CHAT_VERSION_ID, "failed")]
    assert "is used by run 14" in str(failed[0].problem)
    assert retention.deletions()[0].failed == 1


def test_the_decision_of_a_person_counts(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    wanted, other = (store.put(DataKind.DATASET, name, NOON) for name in ("wanted", "other"))
    store.needed = {wanted: "the live model “Claims 3”", other: "the live model “Letters 1”"}
    limit(retention, 10, DataKind.DATASET)
    clock.go_on(20)
    assert retention.run() is None
    questions = {it.object_id: it for it in retention.questions.all()}
    assert set(questions) == {wanted, other}
    assert "Claims 3" in questions[wanted].reason
    assert retention.deletions() == [], "nothing went, so there is no certificate"

    retention.questions.decide(questions[wanted].id, Choice.DELETE, "The customer wants it")
    retention.questions.decide(questions[other].id, Choice.KEEP, "Letters 1 is still needed")
    clock.go_on(1)
    items = retention.items(str(retention.run()))
    assert [it.name for it in items] == ["wanted"]
    assert items[0].decided == "Local user decided to delete it. The customer wants it"
    assert store.names() == ["other"]
    clock.go_on(1)
    store.calls.clear()
    assert retention.run() is None
    assert store.calls == []
    assert [it.is_open(clock()) for it in retention.questions.all()] == [False]
    clock.moment += ASK_AGAIN
    assert [it.is_open(clock()) for it in retention.questions.all()] == [True], "it asks again"
    assert retention.run() is None, "and deletes nothing before the answer"


# -- corner case: two rules apply ------------------------------------------------------------------------ #


def test_the_longest_rule_wins(retention: RetentionService, store: Store, clock: Clock) -> None:
    store.put(DataKind.TRACE, "claims", NOON)
    store.put(DataKind.TRACE, "service", NOON, SERVICE)
    store.put(DataKind.TRACE, "of no project", NOON, None)
    limit(retention, 10)
    limit(retention, 100, project_id=CLAIMS)
    clock.go_on(11)
    assert names_in(retention, retention.run()) == ["service"]
    clock.go_on(80)
    assert retention.run() is None
    clock.go_on(10)
    round_id = retention.run()
    assert names_in(retention, round_id) == ["claims", "of no project"]
    assert {it.rule for it in retention.items(str(round_id))} == {
        f"Traces of this project: 100 days. {WHY}"
    }


def test_a_law_that_demands_deletion_and_a_rule_that_keeps_ask_a_person(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    store.put(DataKind.TRACE, "first", NOON)
    store.put(DataKind.TRACE, "service", NOON, SERVICE)
    limit(retention, 100, project_id=CLAIMS, why="The court asked for it")
    limit(retention, 30, is_law=True, why="Data protection act")
    clock.go_on(31)
    assert names_in(retention, retention.run()) == ["service"], "there, only the law counts"
    (question,) = retention.questions.all()
    assert question.is_open(clock())
    for text in ("100 days", "The court asked for it", "30 days", "Data protection act"):
        assert text in question.reason
    clock.go_on(5)
    assert retention.run() is None
    assert len(retention.questions.all()) == 1, "it asks once"

    retention.questions.decide(question.id, Choice.DELETE, "The court is done")
    store.put(DataKind.TRACE, "second", clock())
    clock.go_on(1)
    items = retention.items(str(retention.run()))
    assert [it.name for it in items] == ["first"]
    assert "because a law demands it. Data protection act" in items[0].rule
    assert items[0].decided == "Local user decided to delete it. The court is done"
    clock.go_on(30)
    assert names_in(retention, retention.run()) == ["second"], "the decision is for both rules"

    # With another rule, the question is a new one.
    store.put(DataKind.TRACE, "third", clock())
    limit(retention, 200, project_id=CLAIMS, why="A second court")
    clock.go_on(31)
    assert retention.run() is None
    (question,) = retention.questions.all()
    assert question.choice is None
    assert "A second court" in question.reason
    retention.questions.decide(question.id, Choice.KEEP, "The court needs it")
    clock.go_on(100)
    assert retention.run() is None
    clock.go_on(100)
    assert names_in(retention, retention.run()) == ["third"], "then both rules want it gone"


def test_a_chart_gets_to_know_since_when_its_numbers_are_gone(
    security: SecurityService, retention: RetentionService, store: Store, clock: Clock
) -> None:
    """The timeline of a model line (#56) reads these entries: `projects/timeline/panels.py`."""

    def told() -> list[tuple[str | None, dict[str, Any]]]:
        found = security.audit.search(AuditFilter(action="security.data_removed_by_rule")).entries
        return [(it.project_id, dict(it.details)) for it in found]

    router = Store(DataKind.LOG)
    router.module = "router"
    retention.register(router)
    first, second = NOON - timedelta(days=60), NOON - timedelta(days=30)
    for at in (first, second, NOON):
        router.put(DataKind.LOG, f"A month until {at:%Y-%m-%d}", at)
    store.put(DataKind.LOG, "a log without a chart", NOON - timedelta(days=60), SERVICE)
    limit(retention, 100, DataKind.LOG)
    clock.go_on(75)
    retention.run()
    assert len(router.items) == 1 and not store.items
    gone = {"what": "traffic", "before": second.isoformat(), "rule_days": 100}
    assert told() == [(CLAIMS, gone)]
    clock.go_on(1)
    retention.run()
    assert told() == [(CLAIMS, gone)], "nothing went, so there is nothing to tell"
    clock.go_on(40)
    retention.run()
    assert told()[0] == (CLAIMS, gone | {"before": NOON.isoformat()})


def test_a_decision_made_before_the_law_counts_is_not_forgotten(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    store.put(DataKind.TRACE, "old", NOON - timedelta(days=50))
    limit(retention, 100)
    clock.go_on(8)
    limit(retention, 30, is_law=True)
    (group,) = retention.coming(timedelta(days=30))
    (item,) = group.items
    assert item.question is not None
    retention.questions.decide(item.question.id, Choice.DELETE, "Yes")
    clock.go_on(1)
    assert retention.run() is None, "the law counts after a week"
    clock.moment += WAIT
    assert names_in(retention, retention.run()) == ["old"]


def test_a_shorter_rule_begins_after_a_week_and_a_longer_one_at_once(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    store.put(DataKind.TRACE, "old", NOON - timedelta(days=60))
    first = limit(retention, 90)
    assert first.from_at == clock() + WAIT
    clock.go_on(8)
    shorter = limit(retention, 5)
    clock.go_on(6)
    assert retention.run() is None
    assert [it.days for it in retention.limits.all()] == [90, 5]
    longer = limit(retention, 200)
    assert longer.from_at == clock()
    assert shorter.id not in {it.id for it in retention.limits.all()}, "it never counted"
    clock.go_on(100)
    assert retention.run() is None
    assert [it.days for it in retention.limits.all()] == [200]


def test_a_rule_that_somebody_removes_counts_for_another_week(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    store.put(DataKind.TRACE, "old", NOON - timedelta(days=60))
    limit(retention, 5)
    clock.go_on(8)
    long = limit(retention, 500, project_id=CLAIMS)
    retention.limits.remove(long.id)
    clock.go_on(6)
    assert retention.run() is None
    clock.go_on(2)
    assert names_in(retention, retention.run()) == ["old"]
    with pytest.raises(NotFoundError):
        retention.limits.remove(new_id())


def test_nobody_can_hide_something_with_a_short_limit_for_the_log(
    retention: RetentionService, store: Store
) -> None:
    with pytest.raises(InvalidError, match="from 90 to"):
        limit(retention, 89, DataKind.LOG)
    with pytest.raises(InvalidError, match="from 1 to 36,500"):
        limit(retention, 0)
    with pytest.raises(ProjectNotFoundError):
        limit(retention, 10, project_id=new_id())


def test_a_kind_that_nobody_can_delete_gets_no_rule(retention: RetentionService) -> None:
    for kind in DataKind:
        if not retention.keepers(kind):
            with pytest.raises(InvalidError, match=f"can delete {TITLES[kind]} by a time limit"):
                limit(retention, 100, kind)


# -- corner case: deletion stops halfway ------------------------------------------------------------------- #


class PowerCutError(BaseException):
    pass


def test_after_a_stop_in_the_middle_the_next_start_goes_on(
    security: SecurityService, store: Store, clock: Clock
) -> None:
    retention = security.retention
    for number in range(5):
        store.put(DataKind.TRACE, f"trace {number}", NOON)
    limit(retention, 10)
    clock.go_on(11)

    def cut(item: StoredItem) -> None:
        if item.name == "trace 2":
            raise PowerCutError

    store.before = cut
    with pytest.raises(PowerCutError):
        retention.run()
    (cut_off,) = retention.deletions()
    assert cut_off.finished_at is None
    assert [it.state for it in retention.items(cut_off.id)] == ["deleted", "deleted", "deleting"]
    with pytest.raises(NotFoundError):
        retention.certificate(cut_off.id)
    half = next(it for it in store.items.values() if it.name == "trace 2")
    assert store.left_of(half) == ["The row of the item.", "The file of the item."]

    store.before = lambda _: None
    retention = begin_again(security, clock, store)
    clock.go_on(0.01)
    retention.work()  # at once, not on the next day
    (whole,) = retention.deletions()
    assert (whole.id, whole.items, whole.failed) == (cut_off.id, 5, 0)
    items = retention.items(whole.id)
    assert [(it.position, it.name) for it in items] == [(n + 1, f"trace {n}") for n in range(5)]
    assert {it.state for it in items} == {"deleted"}
    assert (store.items, store.files, store.index) == ({}, set(), set())
    assert whole.finished_at


def test_somebody_wants_items_gone_now(
    security: SecurityService, retention: RetentionService, store: Store, clock: Clock
) -> None:
    """No rule has to find them, and the certificate says why they went."""
    also = Store(DataKind.DOCUMENT)
    also.module = "also"
    retention.register(also)
    letter = store.items[store.put(DataKind.DOCUMENT, "Letter", clock())]
    data = store.items[store.put(DataKind.DATASET, "Answers", clock())]
    store.put(DataKind.DOCUMENT, "Another letter", clock())
    also.items[letter.id] = letter
    next_round = retention.next_round()
    result = retention.delete_now([data, letter], why="Removal of the letter")
    assert [(it.item.name, it.module, it.deleted) for it in result.items] == [
        ("Letter", "sample", True), ("Letter", "also", True), ("Answers", "sample", True),
    ]  # fmt: skip
    assert store.names() == ["Another letter"] and not also.items
    assert result.certificate_id
    written = retention.items(result.certificate_id)
    assert {it.rule for it in written} == {"Removal of the letter"}
    assert retention.deletion(result.certificate_id).digest
    (entry,) = security.audit.search(AuditFilter(action="security.data_deleted")).entries
    assert entry.object_id == result.certificate_id and entry.actor.name == who.current().name
    assert retention.next_round() == next_round, "the round of the day comes all the same"


def test_what_stands_against_a_deletion_is_said(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    ids = [store.put(DataKind.DATASET, name, clock()) for name in ("Used", "Broken", "Good")]
    used, broken, good = (store.items[it] for it in ids)
    store.needed[used.id] = "a live model"

    def fail(item: StoredItem) -> None:
        if item.id == broken.id:
            raise RuntimeError("the content must not get out")

    store.before = fail
    result = retention.delete_now([used, broken, good], why="Removal 7")
    assert [(it.deleted, it.problem) for it in result.items] == [
        (False, "“Used” is used by a live model."), (False, "An unexpected error."), (True, None),
    ]  # fmt: skip
    assert not retention.questions.all(), "whoever wants it has the answer already"
    assert retention.delete_now([used], why="Removal 7", although_in_use=True).items[0].deleted
    retention._keepers.clear()
    nobody = retention.delete_now([broken], why="Removal 7")
    assert nobody.certificate_id is None and "No part of the app" in str(nobody.items[0].problem)


def test_a_stop_while_somebody_deletes(
    security: SecurityService, store: Store, clock: Clock
) -> None:
    items = [store.items[store.put(DataKind.DATASET, name, clock())] for name in ("One", "Two")]
    store.needed[items[1].id] = "a live model"

    def cut(item: StoredItem) -> None:
        if item.name == "Two":
            raise PowerCutError

    store.before = cut
    with pytest.raises(PowerCutError):
        security.retention.delete_now(items, why="Removal 7", although_in_use=True)
    store.before = lambda _: None
    retention = begin_again(security, clock, store)
    retention._keepers = {store.module: store}
    assert retention.run() is None, "it may still go on in the process of a job"
    (open_one,) = retention.deletions()
    assert open_one.finished_at is None and store.names() == ["Two"]
    # Whoever began it asks again.
    again = retention.delete_now(items, why="Removal 7", although_in_use=True)
    assert all(it.deleted for it in again.items) and not store.names()
    # Nobody goes on with the first one, so the round of a later day ends it.
    clock.go_on(1)
    retention.work()
    first = retention.deletion(open_one.id)
    assert first.finished_at and (first.items, first.failed) == (2, 0)


def test_a_module_that_fails_does_not_stop_the_others(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    for name in ("one", "two", "three"):
        store.put(DataKind.TRACE, name, NOON)
    limit(retention, 10)
    clock.go_on(11)

    def fail(item: StoredItem) -> None:
        if item.name == "two":
            raise OSError("the secret text of a customer")

    store.before = fail
    round_id = str(retention.run())
    failed = next(it for it in retention.items(round_id) if it.name == "two")
    assert (failed.state, failed.problem) == ("failed", "An unexpected error.")
    assert names_in(retention, round_id) == ["one", "three"]
    assert (retention.deletion(round_id).items, retention.deletion(round_id).failed) == (2, 1)
    store.before = lambda _: None
    clock.go_on(1)
    assert names_in(retention, retention.run()) == ["two"], "the next day it tries again"


def test_one_round_a_day(retention: RetentionService, store: Store, clock: Clock) -> None:
    limit(retention, 10)
    clock.go_on(11)
    retention.work()
    store.put(DataKind.TRACE, "late", NOON)
    clock.go_on(0.9)
    retention.work()
    assert store.names() == ["late"]
    assert retention.next_round() == clock() + timedelta(days=0.1)
    clock.go_on(0.1)
    retention.work()
    assert store.names() == []


# -- legal holds -------------------------------------------------------------------------------------------- #


def test_a_hold_stops_the_time_limit_until_a_week_after_its_end(
    security: SecurityService, store: Store, clock: Clock
) -> None:
    retention = security.retention
    store.put(DataKind.TRACE, "claims", NOON)
    store.put(DataKind.TRACE, "service", NOON, SERVICE)
    limit(retention, 10)
    hold = retention.holds.add(guard.PROJECT, CLAIMS, "Case 12 at the court")
    clock.go_on(400)
    assert names_in(retention, retention.run()) == ["service"]
    assert retention.held_projects() == {CLAIMS}
    ended = retention.holds.end(hold.id, "The case is closed")
    assert ended.protects_until == clock() + guard.WAIT
    clock.go_on(6.9)
    assert retention.run() is None
    clock.go_on(0.2)
    assert names_in(retention, retention.run()) == ["claims"]
    assert retention.held_projects() == frozenset()
    actions = [it.action for it in security.audit.all()]
    assert actions.count("security.hold_added") == actions.count("security.hold_ended") == 1


def test_a_hold_on_one_document(
    retention: RetentionService, documents: list[Document], clock: Clock
) -> None:
    sources, first = registry.get(Sources), documents[0]
    hold = retention.holds.add(guard.DOCUMENT, first.id, "Asked for by the court")
    assert hold.object_name == first.name
    limit(retention, 1, DataKind.DOCUMENT)
    clock.go_on(400)
    assert first.id not in {it.id for it in retention.items(str(retention.run()))}
    assert sources.get_text(first.id).text
    with pytest.raises(UnderHoldError):
        retention.refuse_held(object_id=first.id)
    with pytest.raises(UnderHoldError, match="something in this project"):
        retention.refuse_held(project_id=CLAIMS)
    retention.refuse_held(project_id=SERVICE)
    retention.refuse_held(object_id=new_id())
    with pytest.raises(InvalidError, match="under a hold already"):
        retention.holds.add(guard.DOCUMENT, first.id, "Again")


def test_a_hold_that_begins_during_a_round_counts(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    for number in range(3):
        store.put(DataKind.TRACE, f"trace {number}", NOON)
    limit(retention, 10)
    clock.go_on(11)

    def hold(item: StoredItem) -> None:
        """The database refuses, as it does for the tables that it guards."""
        if item.name == "trace 1":
            raise UnderHoldError("A legal hold protects this, so nobody can delete it.")

    store.before = hold
    round_id = str(retention.run())
    assert names_in(retention, round_id) == ["trace 0", "trace 2"]
    assert [it.name for it in retention.items(round_id)] == ["trace 0", "trace 2"]


def test_no_project_under_a_hold_is_deleted_by_half(retention: RetentionService) -> None:
    blocks = Blocks(retention.holds, retention.forget_project)
    assert not blocks.project_blockers(CLAIMS, LineAction.DELETE)
    retention.holds.add(guard.PROJECT, CLAIMS, "Case 12")
    (blocker,) = blocks.project_blockers(CLAIMS, LineAction.DELETE)
    assert "legal hold" in blocker.reason
    line = registry.get(Projects).list_lines(CLAIMS)[0]
    assert blocks.blockers(line.id, LineAction.DELETE)
    assert not blocks.project_blockers(CLAIMS, LineAction.ARCHIVE)
    assert not blocks.project_blockers(SERVICE, LineAction.DELETE)


def test_a_deleted_project_takes_its_rules_along(retention: RetentionService, store: Store) -> None:
    limit(retention, 10, project_id=CLAIMS)
    limit(retention, 20)
    Blocks(retention.holds, retention.forget_project).delete_project(CLAIMS)
    assert [it.days for it in retention.limits.all()] == [20]


def test_a_person_can_only_be_chosen_with_a_login(retention: RetentionService) -> None:
    with pytest.raises(InvalidError, match="without a login"):
        retention.holds.add(guard.PERSON, new_id(), "Case 12")


# -- the activity log --------------------------------------------------------------------------------------- #


def entries(security: SecurityService, clock: Clock, project_id: str | None = None) -> int:
    security.audit.record(
        "security.sample_changed", "sample", "x", {"day": clock().day}, actor=THE_APP,
        project_id=project_id,
    )  # fmt: skip
    head = security.audit.head()
    assert head is not None
    return head.number


def test_the_log_goes_in_whole_months_and_can_still_be_checked(
    security: SecurityService, clock: Clock
) -> None:
    clock.moment = datetime(2027, 1, 10, tzinfo=UTC)
    retention, audit = security.retention, security.audit
    limit(retention, 90, DataKind.LOG)
    numbers = {}
    for month in range(1, 9):
        clock.moment = datetime(2027, month, 20, tzinfo=UTC)
        numbers[month] = entries(security, clock)
    old_head = AuditHead(number=numbers[1], digest=next(audit.all()).digest)
    clock.moment = datetime(2027, 6, 30, tzinfo=UTC)
    round_id = str(retention.run())
    (item,) = retention.items(round_id)
    assert item.name == (f"Entries 1 to {numbers[3]} of the activity log, until 20 March 2027")
    assert audit.first_number() == numbers[3] + 1
    assert min(it.number for it in audit.all()) == numbers[4]
    check = audit.verify()
    assert check.intact, check.reason
    assert check.head is not None
    assert check.checked == check.head.number - numbers[3]
    with pytest.raises(InvalidError, match="was deleted when its time was over"):
        audit.verify(old_head)
    assert audit.verify(check.head).intact
    clock.go_on(1)
    assert [*audit.all()][-1].action == "security.data_deleted", "the deletion itself is in the log"
    clock.moment = datetime(2027, 8, 1, tzinfo=UTC)
    assert names_in(retention, retention.run()) == [
        f"Entries {numbers[4]} to {numbers[4]} of the activity log, until 20 April 2027"
    ]


def test_nothing_but_the_time_limit_can_remove_an_entry(
    security: SecurityService, clock: Clock
) -> None:
    for _ in range(3):
        entries(security, clock)
    query = sa.delete(AuditRow).where(AuditRow.number == 2)
    with pytest.raises(sa.exc.DatabaseError, match="cannot be changed"), db.session() as session:
        session.execute(query)
    security.audit.remove_until(2)
    assert security.audit.verify().intact
    with pytest.raises(sa.exc.DatabaseError, match="cannot be changed"), db.session() as session:
        session.execute(sa.delete(AuditRow).where(AuditRow.number == 3))
    security.audit.remove_until(10_000)
    assert len([*security.audit.all()]) == 1, "the newest one always stays"
    assert security.audit.verify().intact


def test_the_log_goes_on_after_a_stop(security: SecurityService, clock: Clock) -> None:
    for _ in range(10):
        entries(security, clock)
    last = entries(security, clock)
    security.audit.remove_until(3)
    security.audit.remove_until(7, at_once=2)
    assert [it.number for it in security.audit.all()] == list(range(8, last + 1))
    assert security.audit.verify().intact
    security.audit.remove_until(7)
    assert security.audit.first_number() == 8


@pytest.mark.parametrize("stop", ["hold", "siem"])
def test_the_log_stops_before_an_entry_that_somebody_needs(
    security: SecurityService, clock: Clock, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    clock.moment = datetime(2027, 1, 10, tzinfo=UTC)
    limit(security.retention, 90, DataKind.LOG)
    for _ in range(3):
        entries(security, clock)
    needed = entries(security, clock, CLAIMS)
    entries(security, clock)
    clock.moment = datetime(2027, 8, 1, tzinfo=UTC)
    entries(security, clock)
    if stop == "hold":
        security.retention.holds.add(guard.PROJECT, CLAIMS, "Case 12")
    else:
        monkeypatch.setattr(security.retention, "_sent_until", lambda: needed - 1)
    retention = security.retention
    (item,) = retention.items(str(retention.run()))
    assert item.name.startswith(f"Entries 1 to {needed - 1} ")
    clock.go_on(1)
    assert retention.run() is None


# -- the preview -------------------------------------------------------------------------------------------- #


def test_the_preview_says_what_goes_when_and_what_stays(
    retention: RetentionService, store: Store, clock: Clock
) -> None:
    soon = store.put(DataKind.TRACE, "soon", NOON)
    store.put(DataKind.TRACE, "later", NOON + timedelta(days=60))
    held = store.put(DataKind.TRACE, "held", NOON, SERVICE)
    limit(retention, 40)
    retention.holds.add(guard.PROJECT, SERVICE, "Case 12")
    assert retention.coming(timedelta(days=30)) == []
    clock.go_on(20)
    groups = retention.coming(timedelta(days=30))
    assert {it.project_name for it in groups} == {
        it.name for it in registry.get(Projects).list_projects() if it.id in (CLAIMS, SERVICE)
    }
    items = {one.item.id: one for it in groups for one in it.items}
    assert set(items) == {soon, held}
    assert (items[soon].on, items[soon].is_held) == (NOON + timedelta(days=40), False)
    assert items[held].is_held
    assert store.calls == [], "a preview deletes nothing"


# -- the certificate ----------------------------------------------------------------------------------------- #


def test_the_certificate_can_be_checked(
    client: TestClient, security: SecurityService, store: Store, clock: Clock
) -> None:
    retention = security.retention
    item_id = store.put(DataKind.TRACE, "trace", NOON)
    limit(retention, 10)
    clock.go_on(11)
    round_id = str(retention.run())
    file = client.get(f"{API}/deletions/{round_id}/certificate")
    assert file.headers["content-disposition"].endswith(f'"deletion-{round_id}.jsonl"')
    head, line = (json.loads(it) for it in file.text.splitlines())
    assert (head["certificate"], head["deleted"], head["not_deleted"]) == (round_id, 1, 0)
    assert head["backups"]["says"]
    assert line == {
        "position": 1, "module": "sample", "kind": "trace", "id": item_id, "name": "trace",
        "project_id": CLAIMS, "since": NOON.isoformat(),
        "content_digest": hashlib.sha256(b"trace").hexdigest(),
        "rule": f"Traces of every project: 10 days. {WHY}", "decided": None, "state": "deleted",
        "at": clock().isoformat(), "left": [], "problem": None,
    }  # fmt: skip
    entry = [*security.audit.all()][-1]
    assert (entry.action, entry.object_id) == ("security.data_deleted", round_id)
    assert entry.details["certificate_sha256"] == hashlib.sha256(file.content).hexdigest()
    with db.session() as session:
        session.execute(sa.update(DeletedItemRow).values(name="something else"))
    changed = client.get(f"{API}/deletions/{round_id}/certificate").content
    assert entry.details["certificate_sha256"] != hashlib.sha256(changed).hexdigest()


def test_the_certificate_of_a_computer_says_what_its_copies_hold(
    retention: RetentionService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_engine.core.workspace.list_backups", lambda _: ["a", "b"])
    found = backups.in_backups(NOON)
    assert "There are 2 now" in found.says
    assert "does not know about other copies of this computer" in found.says
    monkeypatch.setattr("nx_engine.core.workspace.list_backups", lambda _: [])
    assert backups.in_backups(NOON).says == "The app has no copy of this workspace."


class Copy:
    def __init__(self, id: str, days: int, stays: int) -> None:
        self.id = id
        self.snapshot_at = NOON + timedelta(days=days)
        self.expires_at = self.snapshot_at + timedelta(days=stays)


class Place:
    def __init__(self, *heads: Copy, holds: Sequence[str] = ()) -> None:
        self._heads, self._holds = heads, holds

    def heads(self) -> Sequence[Copy]:
        return self._heads

    def holds(self) -> Sequence[str]:
        return self._holds


def test_the_certificate_of_a_server_names_the_last_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(who, "on_server", lambda: True)

    def play(place: Place) -> BackupsHold:
        monkeypatch.setattr(backup_watch, "with_place", lambda use: use(place))
        return backups.in_backups(NOON)

    found = play(Place(Copy("a", -20, 30), Copy("b", -1, 30), Copy("c", 1, 30)))
    assert (found.count, found.until) == (2, NOON + timedelta(days=29))
    assert "The last one goes on 23 January 2027" in found.says
    found = play(Place(Copy("a", -20, 30), Copy("b", -1, 30), holds=["a"]))
    assert (found.count, found.until) == (2, None)
    assert "Somebody has put a hold on 1 backup" in found.says
    assert play(Place(Copy("c", 1, 30))).count == 0

    def off(_: object) -> None:
        raise BackupsOffError

    monkeypatch.setattr(backup_watch, "with_place", off)
    assert "makes no backups by itself" in backups.in_backups(NOON).says

    def broken(_: object) -> None:
        raise OSError

    monkeypatch.setattr(backup_watch, "with_place", broken)
    found = backups.in_backups(NOON)
    assert (found.count, found.until) == (None, None)
    assert "could not look into the place for backups" in found.says


# -- the routes ----------------------------------------------------------------------------------------------- #


def test_the_routes(
    client: TestClient, security: SecurityService, documents: list[Document], clock: Clock
) -> None:
    body = {"kind": "document", "days": 30, "why": WHY}
    made = client.put(f"{API}/limits", json=body)
    assert made.status_code == 200, made.text
    short = client.put(f"{API}/limits", json={"kind": "log", "days": 5, "why": WHY})
    assert (short.status_code, short.json()["code"]) == (422, "security.time_limit_not_valid")
    seen = client.get(API).json()
    assert [it["days"] for it in seen["limits"]] == [30]
    assert {it["kind"]: it["least_days"] for it in seen["kinds"]}["log"] == 90
    found = client.get(f"{API}/documents", params={"project_id": CLAIMS, "text": "letter 1"}).json()
    assert found == [{"id": documents[0].id, "path": "Letter 1.pdf"}]
    hold = client.post(
        f"{API}/holds", json={"kind": "document", "object_id": documents[0].id, "why": WHY}
    )
    assert hold.status_code == 201, hold.text
    assert client.post(
        f"{API}/holds", json={"kind": "document", "object_id": new_id(), "why": WHY}
    ).status_code == 404  # fmt: skip
    clock.go_on(400)
    coming = client.get(f"{API}/coming").json()
    assert {it["is_held"] for group in coming for it in group["items"]} == {True, False}
    ended = client.post(f"{API}/holds/{hold.json()['id']}/end", json={"why": "Done"})
    assert ended.json()["protects_until"]
    assert [it["ended_why"] for it in client.get(f"{API}/holds").json()] == ["Done"]
    round_id = security.retention.run()
    (one,) = client.get(f"{API}/deletions").json()
    assert (one["id"], one["failed"]) == (round_id, 0)
    items = client.get(f"{API}/deletions/{round_id}", params={"limit": 1}).json()
    assert [it["position"] for it in items] == [1]
    assert client.get(f"{API}/deletions/{new_id()}").status_code == 404
    assert client.get(f"{API}/deletions/{new_id()}/certificate").status_code == 404
    assert client.post(
        f"{API}/questions/{new_id()}", json={"choice": "keep", "why": WHY}
    ).status_code == 404  # fmt: skip
    gone = client.delete(f"{API}/limits/{made.json()['id']}")
    assert gone.status_code == 204
    assert client.get(API).json()["limits"][0]["until_at"]
