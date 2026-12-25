"""SharePoint, against a made-up one. Nothing here ran against a real company."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from nx_engine.contracts.sources import DocumentFilter, DocumentState
from nx_engine.modules.sources.connect import CLIENT_SECRET, SettingsError
from nx_engine.modules.sources.connectors import base, web
from nx_engine.modules.sources.connectors.base import ConnectionProblemError, PlaceKind
from nx_engine.modules.sources.models import SourceRow, SyncRow
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standin_sharepoint import (
    CLIENT,
    DRIVE,
    GRAPH,
    HOST,
    LOGIN,
    SECRET,
    SITE,
    SITE_ID,
    TENANT,
    StandInSharePoint,
    Trouble,
)
from nx_engine.modules.sources.tests.standins import World

SETTINGS: dict[str, Any] = {
    "site": SITE,
    "tenant": TENANT,
    "client_id": CLIENT,
    "library": DRIVE,
}


@dataclass
class Office:
    """A made-up company with one library, and the app connected to it."""

    world: World = field(default_factory=World)
    remote: StandInSharePoint = field(default_factory=StandInSharePoint)
    waits: list[float] = field(default_factory=list)

    def connect(self, **settings: Any) -> SourceRow:
        self.world.security.egress.respond = self.remote.answer
        return self.world.service.create_source(
            "project-1",
            "Claims",
            "sharepoint",
            {**SETTINGS, **settings},
            secrets={CLIENT_SECRET: SECRET},
            allow_addresses=True,
        )

    def sync(self, source: SourceRow) -> SyncRow:
        self.world.gates.approve_all()
        service = self.world.service
        try:
            service.start_sync(source.id)
        except Exception:
            self.world.gates.approve_all()
            service.start_sync(source.id)
        waiting, self.world.jobs.waiting = self.world.jobs.waiting[:1], []
        sync_id = service.run_sync(waiting[0][1])
        self.world.jobs.waiting.clear()
        self.world.jobs.active.clear()
        return service.get_sync(sync_id)

    def paths(self, *states: DocumentState) -> list[str]:
        wanted = DocumentFilter(states=states)
        found: list[str] = []
        cursor = None
        while True:
            page = self.world.service.list_documents(wanted, cursor=cursor, limit=200)
            found += [document.path for document in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return sorted(found)

    def document(self, path: str) -> Any:
        everything = self.world.service.list_documents(DocumentFilter(states=()), limit=200).items
        found = {document.path: document for document in everything}
        assert path in found, sorted(found)
        return found[path]


@pytest.fixture
def office(monkeypatch: pytest.MonkeyPatch) -> Iterator[Office]:
    office = Office()
    real = base.Access

    def access(*args: Any, **values: Any) -> base.Access:
        return real(*args, **{**values, "sleep": office.waits.append})

    monkeypatch.setattr("nx_engine.modules.sources.connections.Access", access)
    yield office


def text(number: int = 0) -> bytes:
    return f"Made-up claim number {number}. The damage was on the left side.".encode()


# Listing


def test_a_library_of_10_000_files_is_listed_completely(office: Office) -> None:
    remote = office.remote
    folders = [remote.add(None, f"Region {n}") for n in range(10)]
    deep = [remote.add(folder, f"Year {n}") for folder in folders for n in range(10)]
    for number in range(10_000):
        remote.add(deep[number % 100], f"claim {number}.txt", b"x")
    source = office.connect()
    connector = office.world.service.connections.open(source)

    connector.check()
    items = list(connector.list_items())

    assert len(items) == 10_000
    assert len({item.id for item in items}) == 10_000
    assert items[0].path == "Region 0/Year 0/claim 0.txt"
    # 10,111 entries on pages of 200, one look at the library, and the token.
    assert sum(call.endswith("/delta") for call in remote.calls) == 51


def test_a_sync_reads_the_files_and_what_sharepoint_says_about_them(office: Office) -> None:
    folder = office.remote.add(None, "Größe & Maß #1 100%")
    office.remote.add(folder, "claim “A” 50% + more.txt", text(1))
    report = office.sync(office.connect())
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 1)
    document = office.document("Größe & Maß #1 100%/claim “A” 50% + more.txt")
    assert document.author == "Sample Person"
    assert document.source_version == "1.0"
    assert document.modified_at == datetime(2026, 2, 5, 8, tzinfo=UTC)
    assert office.world.artifacts.files[document.digest] == text(1)


def test_a_very_long_path_is_read(office: Office) -> None:
    parent = None
    for level in range(12):
        parent = office.remote.add(parent, f"{level} " + "a very long name " * 2)
    office.remote.add(parent, "n" * 120 + ".txt", text())
    office.sync(office.connect())
    [path] = office.paths(DocumentState.STORED)
    assert len(path) > 400
    assert path.count("/") == 12


def test_only_the_chosen_folder_is_read(office: Office) -> None:
    inside = office.remote.add(None, "Final")
    deeper = office.remote.add(inside, "2026")
    office.remote.add(inside, "a.txt", text(1))
    office.remote.add(deeper, "b.txt", text(2))
    outside = office.remote.add(None, "Drafts")
    office.remote.add(outside, "c.txt", text(3))
    source = office.connect(folder=inside)
    office.sync(source)
    assert office.paths() == ["2026/b.txt", "a.txt"]

    office.remote.move(next(i for i, item in office.remote.items.items() if item.name == "a.txt"),
                       outside)  # fmt: skip
    office.sync(source)
    assert office.document("a.txt").state is DocumentState.DELETED


def test_a_token_is_only_sent_to_microsoft_graph(office: Office) -> None:
    """The stand-in fails when a download gets the token. Nothing but reading is ever asked."""
    office.remote.add(None, "a.txt", text())
    office.sync(office.connect())
    assert (HOST, "GET") in office.remote.methods
    assert {method for host, method in office.remote.methods if host != LOGIN} == {"GET"}


# Only what changed


def test_the_next_sync_asks_only_for_changes(office: Office) -> None:
    remote = office.remote
    folder = remote.add(None, "Claims")
    same, edited, renamed, gone = (
        remote.add(folder, f"{name}.txt", text(n))
        for n, name in enumerate(["same", "edited", "renamed", "gone"])
    )
    source = office.connect()
    office.sync(source)
    remote.edit(edited, b"Corrected claim.")
    remote.rename(renamed, "other name.txt")
    remote.delete(gone)
    remote.add(folder, "new.txt", text(9))
    remote.calls.clear()

    report = office.sync(source)

    downloads = [call for call in remote.calls if call.startswith(HOST)]
    assert len(downloads) == 2, "only the edited and the new file are read"
    counts = report.counts
    assert (counts["added"], counts["changed"], counts["moved"], counts["deleted"]) == (1, 1, 1, 1)
    assert (counts["found"], counts["unchanged"]) == (4, 2)
    assert office.document("Claims/edited.txt").source_version == "2.0"
    assert office.document("Claims/other name.txt").version == 1
    assert office.document("Claims/gone.txt").state is DocumentState.DELETED
    assert same


def test_a_folder_with_another_name_moves_its_files(office: Office) -> None:
    folder = office.remote.add(None, "Old name")
    inner = office.remote.add(folder, "2026")
    office.remote.add(inner, "a.txt", text())
    source = office.connect()
    office.sync(source)
    office.remote.rename(folder, "New name")
    office.remote.calls.clear()
    report = office.sync(source)
    assert office.paths() == ["New name/2026/a.txt"]
    assert report.counts["moved"] == 1
    assert not [call for call in office.remote.calls if call.startswith(HOST)]


def test_the_files_of_a_deleted_folder_are_marked(office: Office) -> None:
    folder = office.remote.add(None, "Old")
    office.remote.add(folder, "a.txt", text(1))
    office.remote.add(None, "b.txt", text(2))
    source = office.connect()
    office.sync(source)
    office.remote.delete(folder)
    office.sync(source)
    assert office.document("Old/a.txt").state is DocumentState.DELETED
    assert office.document("b.txt").state is not DocumentState.DELETED


def test_an_old_place_in_the_list_starts_again(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    source = office.connect()
    office.sync(source)
    office.remote.add(None, "b.txt", text(2))
    office.remote.forgets = True
    report = office.sync(source)
    assert (report.state, report.counts["unchanged"], report.counts["added"]) == (
        SyncState.FINISHED,
        1,
        1,
    )


def test_a_file_that_could_not_be_read_is_not_lost(office: Office) -> None:
    """Nothing changes at the source afterwards, so the list of changes would be empty."""
    office.remote.add(None, "a.txt", text(1))
    office.remote.troubles = [Trouble("/content", 500, times=99)]
    source = office.connect()
    report = office.sync(source)
    assert report.counts["skipped_by_reason"] == {"connection": 1}
    office.remote.troubles = []
    report = office.sync(source)
    assert report.counts["added"] == 1


# Slowly


def test_the_sync_slows_down_when_the_service_says_so(office: Office) -> None:
    remote = office.remote
    remote.page_size = 5
    for number in range(30):
        remote.add(None, f"{number}.txt", text(number))
    until = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    remote.troubles = [
        Trouble("/delta", 429, times=3, headers={"Retry-After": "7"}),
        Trouble("/content", 429, times=2, headers={"Retry-After": "11"}),
        Trouble("/content", 503, times=2, headers={"Retry-After": until}),
        Trouble("/content", 503, times=2),
        Trouble("/content", 502, times=1),
    ]
    report = office.sync(office.connect())
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 30)
    assert len(office.paths(DocumentState.STORED)) == 30
    # 3 × 7, 2 × 11 and about 2 × 30 seconds, and some more without a number.
    assert 100 < sum(office.waits) < 130


def test_a_service_that_asks_for_too_much_patience(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web, "MAX_WAIT_SECONDS", 100.0)
    office.remote.add(None, "a.txt", text(1))
    source = office.connect()
    office.sync(source)
    office.remote.troubles = [Trouble("/delta", 429, 99, {"Retry-After": "60"})]
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert "asks to wait longer" in str(report.error)
    assert office.document("a.txt").state is not DocumentState.DELETED


def test_a_sync_can_be_ended_while_it_waits(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    source = office.connect()
    office.remote.troubles = [Trouble("/delta", 429, 99, {"Retry-After": "60"})]
    sync_id = office.world.service.run_sync(
        {"source_id": source.id}, should_stop=lambda: sum(office.waits) > 5
    )
    assert office.world.service.get_sync(sync_id).state == SyncState.CANCELLED
    assert sum(office.waits) < 7


def test_a_broken_connection_is_tried_again(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    breaks = iter([True, True, False])

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/delta") and next(breaks, False):
            raise httpx.ConnectError("made up")
        return office.remote.answer(request)

    source = office.connect()
    office.world.security.egress.respond = answer
    assert office.sync(source).counts["added"] == 1


def test_a_download_that_breaks_off_is_read_again(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    breaks = iter([True])

    class Half(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"Made-up"
            raise httpx.ReadError("made up")

    office.remote.on_download = lambda _: (
        httpx.Response(200, stream=Half()) if next(breaks, False) else None
    )
    office.sync(office.connect())
    assert office.world.artifacts.files[office.document("a.txt").digest] == text(1)


def test_no_connection_at_all_marks_nothing_as_deleted(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    source = office.connect()
    office.sync(source)

    def dead(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("made up")

    office.world.security.egress.respond = dead
    report = office.sync(source)
    assert (report.state, report.error) == (SyncState.FAILED, _NO_SIGN_IN)
    assert office.document("a.txt").state is not DocumentState.DELETED


_NO_SIGN_IN = "The sign-in service of Microsoft does not answer."

# Who may read


def test_the_message_says_exactly_what_to_ask_for(office: Office) -> None:
    source = office.connect()
    office.remote.allowed = False
    with pytest.raises(ConnectionProblemError) as raised:
        office.world.service.check_source(source.id)
    assert "administrator has not allowed the app" in raised.value.detail
    for part in (
        SITE,
        CLIENT,
        "Sites.Selected",
        "admin consent",
        "“read”",
        "guide for your administrator",
    ):
        assert part in raised.value.next_step


@pytest.mark.parametrize(
    ("error", "text", "words"),
    [
        ("invalid_grant", "AADSTS65001: made up", "has not allowed the app"),
        ("invalid_client", "AADSTS7000215: Invalid client secret", "secret of this source is not"),
        ("invalid_client", "AADSTS7000222: made up", "secret of this source has expired"),
        ("unauthorized_client", "AADSTS700016: made up", "no app registration with the client ID"),
        ("access_denied", "AADSTS53003: made up", "Conditional Access"),
        ("invalid_tenant", "AADSTS90002: made up", "does not know the company"),
        ("odd", f"AADSTS1: Your secret {SECRET} is odd.\r\nTrace ID: 1", "(AADSTS1)"),
    ],
)
def test_each_refused_sign_in_has_its_own_words(
    office: Office, error: str, text: str, words: str
) -> None:
    source = office.connect()
    office.remote.token_error = (error, text)
    with pytest.raises(ConnectionProblemError) as raised:
        office.world.service.check_source(source.id)
    assert words in raised.value.detail
    assert raised.value.next_step
    assert SECRET not in raised.value.detail


def test_the_token_expires_during_a_long_sync(office: Office) -> None:
    for number in range(20):
        office.remote.add(None, f"{number}.txt", text(number))
    office.remote.token_uses = 6
    report = office.sync(office.connect())
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 20)
    assert len({call for call in office.remote.calls if call.endswith("/delta")}) == 1
    assert len(office.remote.good_tokens) == 1, "each token was used until it was refused"


def test_nothing_is_sent_before_the_user_allowed_the_addresses(office: Office) -> None:
    office.world.security.egress.respond = office.remote.answer
    service = office.world.service
    source = service.create_source(
        "project-1", "Claims", "sharepoint", SETTINGS, secrets={CLIENT_SECRET: SECRET}
    )
    found = [(address.host, allowed) for address, allowed in service.connections.addresses(source)]
    assert found == [(HOST, False), (GRAPH, False), (LOGIN, False)]
    with pytest.raises(ConnectionProblemError, match="allow"):
        service.check_source(source.id)
    assert office.remote.calls == []

    service.update_source(source.id, allow_addresses=True)
    service.check_source(source.id)
    assert all(allowed for _, allowed in service.connections.addresses(source))


def test_the_addresses_close_with_the_last_source_that_needs_them(office: Office) -> None:
    first, second = office.connect(), office.connect(site=f"https://fabrikam-{HOST}/sites/B")
    egress = office.world.security.egress
    office.world.service.remove_source(first.id)
    assert {rule.host for rule in egress.rules()} == {f"fabrikam-{HOST}", GRAPH, LOGIN}
    office.world.service.remove_source(second.id)
    assert egress.rules() == []


# One file at a time


def test_the_newest_published_version_is_used(office: Office) -> None:
    remote = office.remote
    drafted = remote.add(None, "drafted.txt", b"First version.")
    remote.edit(drafted, b"Second version.", "2.0")
    remote.edit(drafted, b"A draft for the third.", "2.1")
    remote.edit(drafted, b"A better draft.", "2.2")
    never = remote.add(None, "never published.txt", b"Only a draft.")
    remote.items[never].versions = [("0.1", b"Only a draft.")]
    source = office.connect()
    office.sync(source)

    document = office.document("drafted.txt")
    assert document.source_version == "2.0"
    assert office.world.artifacts.files[document.digest] == b"Second version."
    skipped = office.document("never published.txt")
    assert skipped.state is DocumentState.SKIPPED
    assert "never been published" in str(skipped.state_reason)

    remote.edit(drafted, b"Third version.", "3.0")
    office.sync(source)
    document = office.document("drafted.txt")
    assert (document.version, document.source_version) == (2, "3.0")


def test_versions_are_known_when_the_list_does_not_name_them(office: Office) -> None:
    office.remote.tells_versions = False
    office.remote.add(None, "a.txt", text(1))
    id_ = office.remote.add(None, "b.txt", text(2))
    office.remote.edit(id_, text(3))
    office.sync(office.connect())
    assert office.document("a.txt").source_version == "1.0"
    assert office.document("b.txt").source_version == "2.0"


def test_a_list_that_refuses_to_name_versions(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/delta") and "publication" in str(request.url):
            return httpx.Response(400, json={"error": {"code": "invalidRequest"}})
        return office.remote.answer(request)

    source = office.connect()
    office.world.security.egress.respond = answer
    assert office.sync(source).counts["added"] == 1


def test_files_that_cannot_be_read_are_listed_with_the_reason(office: Office) -> None:
    remote = office.remote
    remote.add(None, "fine.txt", text(1))
    checked_out = remote.add(None, "checked out.txt", text(2))
    remote.set(checked_out, publication={"level": "checkout", "versionId": "1.0"})
    remote.add(None, "private.txt", text(3))
    remote.add(None, "archived.txt", text(4))
    remote.add(None, "infected.docx", text(5), malware={"description": "made up"})
    remote.add(None, "notes", None, package={"type": "oneNote"})
    remote.add(None, "elsewhere", None, remoteItem={"id": "x"})
    remote.add(None, "empty.txt", b"")
    remote.add(None, "labelled.docx", samples.ole("EncryptedPackage", "DRMEncryptedTransform"))
    remote.troubles = [
        Trouble(f"/items/{_id(remote, 'private.txt')}/content", 403, code="accessDenied"),
        Trouble(f"/items/{_id(remote, 'archived.txt')}/content", 400, code="fileArchived"),
    ]
    source = office.connect()
    report = office.sync(source)

    assert report.counts["added"] == 1
    assert report.counts["skipped_by_reason"] == {
        ProblemCode.CHECKED_OUT: 1,
        ProblemCode.NO_PERMISSION: 1,
        ProblemCode.ARCHIVED: 1,
        ProblemCode.PROTECTED: 2,
        ProblemCode.UNSUPPORTED: 1,
        ProblemCode.LINK_OUTSIDE: 1,
        ProblemCode.EMPTY: 1,
    }
    labelled = office.document("labelled.docx")
    assert labelled.state is DocumentState.SKIPPED
    assert "information protection label" in str(labelled.state_reason)

    remote.set(checked_out, publication={"level": "published", "versionId": "1.0"})
    assert office.sync(source).counts["added"] == 3, "checked in, allowed and brought back"


def _id(remote: StandInSharePoint, name: str) -> str:
    return next(id_ for id_, item in remote.items.items() if item.name == name)


# Choosing the place


def test_choose_a_site_a_library_and_a_folder(office: Office) -> None:
    inner = office.remote.add(office.remote.add(None, "Final"), "2026")
    office.remote.add(None, "a.txt", text(1))
    source = office.connect(library=None)
    service = office.world.service
    with pytest.raises(ConnectionProblemError, match="No library is chosen"):
        service.check_source(source.id)

    [site] = service.list_places(source.id)
    assert (site.id, site.settings) == (f"site/{SITE_ID}", None)
    [library] = service.list_places(source.id, site.id)
    assert (library.kind, library.name) == (PlaceKind.LIBRARY, "Documents")
    [folder] = service.list_places(source.id, library.id)
    [deeper] = service.list_places(source.id, folder.id)
    assert deeper.settings == {"library": DRIVE, "folder": inner}
    assert deeper.settings is not None
    service.update_source(source.id, settings={**deeper.settings, "place": "Final / 2026"})
    service.check_source(source.id)


@pytest.mark.parametrize(
    "address",
    [
        SITE,
        f"{SITE}/Shared%20Documents/Forms/AllItems.aspx?id=1",
        f"{HOST}/sites/claims",
        SITE_ID,
    ],
)
def test_a_site_is_found_by_its_address_or_id(office: Office, address: str) -> None:
    source = office.connect()
    [site] = office.world.service.list_places(source.id, None, address)
    assert site.id == f"site/{SITE_ID}"


def test_searching_needs_a_wider_permission(office: Office) -> None:
    source = office.connect()
    with pytest.raises(ConnectionProblemError) as raised:
        office.world.service.list_places(source.id, None, "claims")
    assert "Enter the address of the site" in raised.value.next_step
    office.remote.may_search = True
    assert len(office.world.service.list_places(source.id, None, "claims")) == 1


@pytest.mark.parametrize(
    "wrong",
    [
        {"site": "https://example.com/sites/Claims"},
        {"site": "http://contoso.sharepoint.com/sites/Claims"},
        {"site": "https://user@contoso.sharepoint.com/sites/Claims"},
        {"site": "https://contoso.sharepoint.com.example.com/x"},
        {"tenant": "../common"},
        {"client_id": "abc"},
    ],
)
def test_settings_that_cannot_be_right(office: Office, wrong: dict[str, str]) -> None:
    with pytest.raises(SettingsError):
        office.connect(**wrong)


def test_the_secret_is_never_in_the_settings_or_the_log(office: Office) -> None:
    office.remote.add(None, "a.txt", text(1))
    source = office.connect()
    office.sync(source)
    assert SECRET not in str(source.settings)
    assert SECRET not in str(office.world.security.audit.__dict__)
