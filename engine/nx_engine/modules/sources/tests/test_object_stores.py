"""Amazon S3 and Azure Blob Storage, against made-up ones. Nothing here ran against a real
account. What only one of them does is in ``test_s3.py`` and ``test_azure_blob.py``."""

from __future__ import annotations

import logging
import tracemalloc
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from nx_engine.contracts.security import EgressPurpose
from nx_engine.contracts.sources import DocumentState
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.sources.connect import ACCOUNT_KEY, SECRET_KEY, open_connector
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    HasPlaces,
    PlaceKind,
    StoppedError,
)
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests import standin_azure, standin_s3
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_azure import StandInAzure
from nx_engine.modules.sources.tests.standin_s3 import StandInS3

S3: dict[str, Any] = {"region": standin_s3.REGION, "key_id": "AKIAMADEUP"}
AZURE: dict[str, Any] = {"account": standin_azure.ACCOUNT}


@dataclass
class Store(Company):
    """A company with a bucket, or with a container."""

    kind: str = "s3"
    remote: StandInS3 | StandInAzure = field(kw_only=True)

    @property
    def place(self) -> str:
        return standin_s3.BUCKET if self.kind == "s3" else standin_azure.CONTAINER

    def connect(self, prefix: str = "", place: str | None = None) -> SourceRow:
        name = self.place if place is None else place
        if self.kind == "s3":
            settings = {**S3, "bucket": name, "prefix": prefix}
            return self.connect_to(self.remote.answer, "s3", settings, {SECRET_KEY: "made-up"})
        settings = {**AZURE, "container": name, "prefix": prefix}
        return self.connect_to(
            self.remote.answer, "azure_blob", settings, {ACCOUNT_KEY: standin_azure.KEY}
        )

    def archive(self, key: str) -> None:
        if isinstance(self.remote, StandInS3):
            self.remote.put(key, b"old", storage="GLACIER")
        else:
            self.remote.put(key, b"old", AccessTier="Archive")

    def refuse_next(self, *answers: httpx.Response) -> None:
        self.remote.troubles += answers

    def denied(self) -> httpx.Response:
        if self.kind == "s3":
            return standin_s3.error(403, "AccessDenied", "Access Denied")
        return standin_azure.error(403, "AuthorizationPermissionMismatch", "made up")

    def asked_for(self, key: str) -> int:
        return sum(call.url.path.endswith(f"/{self.place}/{key}") for call in self.remote.calls)


@pytest.fixture(params=["s3", "azure_blob"])
def store(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    kind = request.param
    store = Store(kind=kind, remote=StandInS3() if kind == "s3" else StandInAzure())
    note_waits(store, monkeypatch)
    yield store


def text(number: int = 0) -> bytes:
    return f"Made-up claim number {number}. The damage was on the left side.".encode()


def test_a_sync_reads_the_files_and_the_next_one_only_what_changed(store: Store) -> None:
    strange = "Größe & Maß #1/claim “A” 50% + more?.txt"
    store.remote.put(strange, text(1))
    store.remote.put("b.txt", text(2))
    store.remote.put("c.txt", text(3))
    source = store.connect()
    report = store.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 3)
    assert store.document(strange).modified_at is not None

    store.remote.calls.clear()
    store.remote.put("b.txt", text(20))
    store.remote.delete("c.txt")
    store.remote.put("d.txt", text(4))
    report = store.sync(source)
    assert (report.counts["added"], report.counts["changed"], report.counts["deleted"]) == (1, 1, 1)
    assert store.document("b.txt").version == 2
    # The check opens the first, the middle and the last file until one can be read.
    assert store.asked_for("d.txt") == 1
    assert store.document("c.txt").state is DocumentState.DELETED


def test_a_file_that_moved_is_the_same_document(store: Store) -> None:
    store.remote.put("in/a.txt", text(1))
    source = store.connect()
    store.sync(source)
    before = store.document("in/a.txt").id
    store.remote.delete("in/a.txt")
    store.remote.put("done/a.txt", text(1))
    store.sync(source)
    assert store.document("done/a.txt").id == before


def test_names_that_only_look_like_folders_are_ignored(store: Store) -> None:
    store.remote.put("contracts/", b"")
    store.remote.put("contracts/2026/", b"")
    store.remote.put("old_$folder$", b"")
    store.remote.put("contracts/a.txt", text(1))
    store.remote.put("contracts/empty.txt", b"")
    report = store.sync(store.connect())
    assert report.counts["found"] == 2
    assert store.document("contracts/empty.txt").state_reason == "The file is empty."
    assert store.paths() == ["contracts/a.txt", "contracts/empty.txt"]


def test_a_name_that_means_another_place_in_an_address_is_not_asked_for(store: Store) -> None:
    store.remote.put("a/../../other/b.txt", text(1))
    store.remote.put("a//b.txt", text(2))
    store.remote.put("c.txt", text(3))
    store.sync(store.connect())
    assert "is only “.” or “..”" in store.document("a/../../other/b.txt").state_reason
    assert store.document("a//b.txt").state_reason is None
    assert not any("other" in call.url.path for call in store.remote.calls)


def test_a_prefix_cuts_out_a_part(store: Store) -> None:
    for key in ("contracts/a.txt", "contracts/in/b.txt", "contracts-old/c.txt", "d.txt"):
        store.remote.put(key, text(len(key)))
    store.sync(store.connect(prefix="contracts/"))
    assert store.paths() == ["contracts/a.txt", "contracts/in/b.txt"]


def test_an_archived_file_is_skipped_and_never_asked_for(store: Store) -> None:
    store.archive("old.pdf")
    store.remote.put("z.txt", text(1))
    source = store.connect()
    report = store.sync(source)
    assert report.state == SyncState.FINISHED
    assert "in an archive" in store.document("old.pdf").state_reason
    assert store.asked_for("old.pdf") == 0

    store.remote.put("old.pdf", b"%PDF-1.4 brought back")
    store.sync(source)
    assert store.asked_for("old.pdf") > 0


def test_a_file_that_is_deleted_after_the_list_is_noted(store: Store) -> None:
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        store.remote.put(name, text(ord(name[0])))
    source = store.connect()
    real = store.remote.answer
    asked: list[bool] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/b.txt") and not asked:
            asked.append(True)
            store.remote.delete("b.txt")
        return real(request)

    store.world.security.egress.respond = answer
    report = store.sync(source)
    assert report.state == SyncState.FINISHED
    assert report.counts["added"] == 3
    assert "was deleted between listing and reading" in store.document("b.txt").state_reason
    store.sync(source)
    assert store.document("b.txt").state is DocumentState.DELETED


def test_a_file_that_changes_after_the_list_is_read_as_it_is_now(store: Store) -> None:
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        store.remote.put(name, text(ord(name[0])))
    source = store.connect()
    real = store.remote.answer
    asked: list[bool] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/b.txt") and not asked:
            asked.append(True)
            store.remote.put("b.txt", b"changed meanwhile")
        return real(request)

    store.world.security.egress.respond = answer
    store.sync(source)
    digest = store.document("b.txt").digest
    assert store.world.artifacts.files[digest] == b"changed meanwhile"
    store.remote.calls.clear()
    store.sync(source)
    assert store.asked_for("b.txt") <= 1  # The check may open it. The sync does not.
    assert store.document("b.txt").version == 1


def test_a_right_to_list_alone_is_said_once_and_not_for_each_file(store: Store) -> None:
    for number in range(9):
        store.remote.put(f"{number}.txt", text(number))
    source = store.connect()
    real = store.remote.answer

    def answer(request: httpx.Request) -> httpx.Response:
        return store.denied() if request.url.path.endswith(".txt") else real(request)

    store.world.security.egress.respond = answer
    with pytest.raises(ConnectionProblemError, match="may list the files in “claims") as found:
        store.world.service.check_source(source.id)
    wanted = "“s3:GetObject” on arn:aws:s3:::claims-documents/*"
    assert (wanted if store.kind == "s3" else "Read (r)") in found.value.next_step
    assert store.sync(source).state == SyncState.FAILED


def test_one_file_without_the_right_to_read_does_not_stop_the_others(store: Store) -> None:
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        store.remote.put(name, text(ord(name[0])))
    source = store.connect()
    real = store.remote.answer
    store.world.security.egress.respond = lambda request: (
        store.denied() if request.url.path.endswith("/b.txt") else real(request)
    )
    report = store.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 3)
    assert "is not allowed to read this file" in store.document("b.txt").state_reason
    store.world.security.egress.respond = real
    assert store.sync(source).counts["added"] == 1


def test_a_list_that_ends_too_early_deletes_nothing(store: Store) -> None:
    store.remote.put("a.txt", text(1))
    source = store.connect()
    store.sync(source)
    cut_off = {
        "s3": "<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>",
        "azure_blob": "<EnumerationResults><Blobs></Blobs></EnumerationResults>",
    }[store.kind]
    store.refuse_next(httpx.Response(200, text=cut_off))
    report = store.sync(source)
    assert report.state == SyncState.FAILED
    assert "ended the list of files too early" in str(report.error)
    assert store.document("a.txt").state is not DocumentState.DELETED


@pytest.mark.parametrize(
    "answer",
    [
        "<html>Sign in to the network</html",
        "",
        '<!DOCTYPE a [<!ENTITY b "bbbb">]><ListBucketResult>&b;</ListBucketResult>',
    ],
)
def test_an_answer_of_something_else_is_explained(store: Store, answer: str) -> None:
    source = store.connect()
    store.refuse_next(httpx.Response(200, text=answer))
    with pytest.raises(ConnectionProblemError, match="does not understand"):
        store.world.service.check_source(source.id)


def test_a_place_that_is_not_there_is_named(store: Store) -> None:
    source = store.connect(place="nothing-here")
    with pytest.raises(ConnectionProblemError, match=r"no (bucket|container) “nothing-here”"):
        store.world.service.check_source(source.id)


def test_without_a_place_the_user_is_asked_to_choose_one(store: Store) -> None:
    source = store.connect(place="")
    with pytest.raises(ConnectionProblemError, match="is chosen for this source yet"):
        store.world.service.check_source(source.id)


def test_the_place_can_be_chosen_from_a_list(store: Store) -> None:
    store.remote.put("contracts/2026/a.txt", text(1))
    store.remote.put("contracts/2025/b.txt", text(2))
    store.remote.put("letters & more/c.txt", text(3))
    store.remote.put("d.txt", text(4))
    service, source = store.world.service, store.connect(place="")

    first = {place.name: place for place in service.list_places(source.id)}
    assert first[store.place].kind in {PlaceKind.BUCKET, PlaceKind.CONTAINER}
    inside = service.list_places(source.id, first[store.place].id)
    assert [place.name for place in inside] == ["contracts", "letters & more"]
    years = service.list_places(source.id, inside[0].id)
    assert [place.name for place in years] == ["2025", "2026"]
    assert years[1].settings is not None
    service.update_source(source.id, settings=years[1].settings)
    store.sync(service.get_source(source.id))
    assert store.paths() == ["contracts/2026/a.txt"]


def test_who_may_not_list_all_places_sees_the_one_that_is_named(store: Store) -> None:
    store.remote.put("contracts/2026/a.txt", text(1))
    source = store.connect(prefix="contracts/")
    store.refuse_next(store.denied())
    (place,) = store.world.service.list_places(source.id)
    assert place.name == f"{store.place}/contracts/"
    assert [p.name for p in store.world.service.list_places(source.id, place.id)] == ["2026"]

    nowhere = store.connect(place="")
    store.refuse_next(store.denied())
    with pytest.raises(ConnectionProblemError, match="It does not need to") as found:
        store.world.service.list_places(nowhere.id)
    assert "enter the name of the" in found.value.next_step


def test_the_store_asks_to_wait_and_the_app_does(store: Store) -> None:
    store.remote.put("a.txt", text(1))
    source = store.connect()
    busy = httpx.Response(503, headers={"Retry-After": "7"}, text="<Error><Code>SlowDown</Code>")
    store.refuse_next(busy, httpx.Response(500))
    assert store.sync(source).state == SyncState.FINISHED
    assert sum(store.waits[:14]) == 7


def test_no_name_and_no_key_goes_into_the_log(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)  # As the engine does.
    store.remote.put("letters/a.txt", text(1))
    store.sync(store.connect(prefix="letters/"))
    assert "HTTP Request: GET" in caplog.text
    assert "letters" not in caplog.text
    assert "made-up" not in caplog.text and standin_azure.KEY not in caplog.text


def test_the_same_document_in_both_stores_is_stored_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The third acceptance criterion."""
    company = Company()
    note_waits(company, monkeypatch)
    s3, azure = StandInS3(), StandInAzure()
    s3.put("contracts/a.txt", text(1))
    azure.put("copies/the same.txt", text(1))

    def answer(request: httpx.Request) -> httpx.Response:
        return (s3 if "amazonaws" in request.url.host else azure).answer(request)

    first = company.connect_to(
        answer, "s3", {**S3, "bucket": standin_s3.BUCKET}, {SECRET_KEY: "made-up"}
    )
    second = company.connect_to(
        answer,
        "azure_blob",
        {**AZURE, "container": standin_azure.CONTAINER},
        {ACCOUNT_KEY: standin_azure.KEY},
    )
    company.sync(first)
    company.sync(second)
    a, b = company.document("contracts/a.txt"), company.document("copies/the same.txt")
    assert a.id != b.id
    assert a.digest == b.digest
    assert list(company.world.artifacts.files) == [a.digest]


# Many files


class _Many:
    """100,000 names on pages, made one page at a time, so that the test needs no memory."""

    def __init__(self, kind: str, count: int) -> None:
        self.kind, self.count, self.pages = kind, count, 0

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.pages += 1
        asked = request.url.params
        name = "continuation-token" if self.kind == "s3" else "marker"
        size = 1000 if self.kind == "s3" else int(asked["maxresults"])
        start = int(asked.get(name, "0"))
        numbers = range(start, min(start + size, self.count))
        more = start + size if start + size < self.count else None
        if self.kind == "s3":
            lines = "".join(
                f"<Contents><Key>claims/{n:06d}.pdf</Key><Size>1000</Size><ETag>&quot;{n}&quot;"
                "</ETag><LastModified>2026-01-05T08:00:00.000Z</LastModified>"
                "<StorageClass>STANDARD</StorageClass></Contents>"
                for n in numbers
            )
            token = f"<NextContinuationToken>{more}</NextContinuationToken>" if more else ""
            is_cut = "true" if more else "false"
            body = f"<IsTruncated>{is_cut}</IsTruncated>{token}{lines}"
            return httpx.Response(200, text=f"<ListBucketResult>{body}</ListBucketResult>")
        lines = "".join(
            f"<Blob><Name>claims/{n:06d}.pdf</Name><Properties><Etag>{n}</Etag>"
            "<Content-Length>1000</Content-Length></Properties></Blob>"
            for n in numbers
        )
        end = f"<Blobs>{lines}</Blobs><NextMarker>{more or ''}</NextMarker>"
        return httpx.Response(200, text=f"<EnumerationResults>{end}</EnumerationResults>")


@pytest.mark.parametrize("kind", ["s3", "azure_blob"])
def test_100_000_files_are_listed_page_by_page(kind: str) -> None:
    """The first acceptance criterion."""
    security, remote = FakeSecurity(), _Many(kind, 100_000)
    security.egress.respond = remote.answer
    host = standin_s3.HOST if kind == "s3" else standin_azure.HOST
    security.egress.allow(host, 443, EgressPurpose.SOURCE_SYNC)
    security.secrets.put("sources/one/secret_key", "made-up", label="x", screen_path="/x")
    security.secrets.put("sources/one/account_key", standin_azure.KEY, label="x", screen_path="/x")
    progress: list[int] = []
    settings = {**S3, "bucket": "claims"} if kind == "s3" else {**AZURE, "container": "claims"}
    connector = open_connector(kind, settings, Access("one", security, found=progress.append))
    first = connector.list_items()
    next(first)  # Everything that Python loads is there now.
    del first

    tracemalloc.start()
    try:
        count = sum(1 for _ in connector.list_items())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == 100_000
    assert progress[-1] == 100_000
    assert remote.pages == 1 + 100_000 // (1000 if kind == "s3" else 2000)
    # One page needs a few megabytes. All files together would need more than fifty.
    assert peak < 16_000_000


def test_a_long_list_can_be_stopped(store: Store) -> None:
    store.connect()
    security, remote = store.world.security, _Many(store.kind, 10_000)
    security.egress.respond = remote.answer
    source = store.connect()
    security.egress.respond = remote.answer
    access = Access(source.id, security, should_stop=lambda: remote.pages >= 2)
    with pytest.raises(StoppedError):
        list(open_connector(source.kind, source.settings, access).list_items())
    assert remote.pages == 2


def test_both_have_places(store: Store) -> None:
    source = store.connect()
    assert isinstance(store.world.service.connections.open(source), HasPlaces)
