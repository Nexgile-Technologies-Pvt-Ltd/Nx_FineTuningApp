"""What every connector to another computer has to do. Each test runs once for each of them,
against a made-up service. Nothing here ran against a real account.

A new connector gets a ``Remote`` in ``remotes.py``, and is not finished before all of this passes.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.api import get_guide
from nx_engine.modules.sources.connect import KINDS, addresses, open_connector, secret_name
from nx_engine.modules.sources.connectors import confluence_cloud, google_drive, google_storage
from nx_engine.modules.sources.connectors.base import Access, StoppedError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.remotes import REMOTES, Remote

NAMES = ("a.txt", "b.txt", "c.txt", "d.txt")
STRANGE = "Größe & Maß #1, claim “A” 50% + more.txt"


@dataclass
class Office(Company):
    remote: Remote = field(kw_only=True)

    def connect(self) -> SourceRow:
        remote = self.remote
        return self.connect_to(remote.answer, remote.kind, remote.settings, remote.secrets)

    def file(self, name: str) -> object:
        return self.document(self.remote.folder + name)

    def content(self, name: str) -> bytes:
        return self.world.artifacts.files[self.document(self.remote.folder + name).digest]

    def put(self, *names: str) -> None:
        for name in names:
            self.remote.put(name, text(name))


@pytest.fixture(params=sorted(REMOTES))
def office(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Office]:
    office = Office(remote=REMOTES[request.param]())
    office.remote.install(monkeypatch)
    note_waits(office, monkeypatch)
    yield office
    office.world.service.connections.close()


def text(name: str) -> bytes:
    return f"Made-up claim {name}. The damage was on the left side.".encode()


def test_no_kind_of_source_is_forgotten_here() -> None:
    tested = {remote().kind for remote in REMOTES.values()}
    assert tested == {name for name, kind in KINDS.items() if not kind.is_local}


RIGHTS = {
    "sharepoint": ("Sites.Selected",),
    "s3": ("s3:ListBucket", "s3:GetObject"),
    "azure_blob": ("Storage Blob Data Reader",),
    "google_drive": (*google_drive.SCOPES, "**Viewer**"),
    "google_storage": (*google_storage.SCOPES, "roles/storage.objectViewer"),
    "confluence": confluence_cloud.SCOPES,
    "smb": ("| Windows, the share | **Read** |",),
}


@pytest.mark.parametrize("remote", REMOTES.values(), ids=REMOTES)
def test_the_guide_names_the_smallest_right_and_every_address(remote: type[Remote]) -> None:
    guide = get_guide(remote.kind).text
    for part in RIGHTS[remote.kind]:
        assert part in guide
    fixed = ("googleapis.com", "microsoft.com", "microsoftonline.com", "atlassian.com")
    for address in addresses(remote.kind, remote.settings):
        assert not address.host.endswith(fixed) or f"`{address.host}`" in guide
    assert "## State of this guide" in guide


def test_the_first_sync_reads_all_and_the_next_one_only_what_changed(office: Office) -> None:
    office.put(*NAMES, STRANGE)
    source = office.connect()
    report = office.sync(source)
    assert report.state == SyncState.FINISHED
    assert report.counts["added"] == 5 + office.remote.from_the_start
    assert office.content(STRANGE) == text(STRANGE)

    office.remote.reads = []
    office.remote.put("b.txt", b"changed, and longer than before. " * 3)
    office.remote.delete("c.txt")
    office.remote.put("e.txt", text("e.txt"))
    report = office.sync(source)
    counts = report.counts
    assert (counts["added"], counts["changed"], counts["deleted"]) == (1, 1, 1)
    assert sorted(set(office.remote.reads)) == ["b.txt", "e.txt"]
    assert office.document(office.remote.folder + "b.txt").version == 2
    assert office.document(office.remote.folder + "c.txt").state is DocumentState.DELETED

    office.remote.reads = []
    report = office.sync(source)
    assert {name for name, count in report.counts.items() if count} == {"found", "unchanged"}
    assert office.remote.reads == []


def test_a_list_on_many_pages_is_read_to_its_end(office: Office) -> None:
    names = [f"{number:02}.txt" for number in range(10)]
    office.put(*names)
    report = office.sync(office.connect())
    assert report.counts["added"] == 10 + office.remote.from_the_start
    assert office.remote.lists >= 4 or not office.remote.shows_pages


def test_a_file_with_another_name_is_the_same_document(office: Office) -> None:
    office.put("a.txt", "b.txt")
    source = office.connect()
    office.sync(source)
    before = office.document(office.remote.folder + "a.txt").id
    office.remote.rename("a.txt", "z.txt")
    report = office.sync(source)
    assert office.document(office.remote.folder + "z.txt").id == before
    assert not report.counts.get("added") and not report.counts.get("deleted")


def test_a_busy_service_is_given_the_time_that_it_asks_for(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    seconds = office.remote.be_busy()
    report = office.sync(source)
    assert report.state == SyncState.FINISHED
    assert seconds <= sum(office.waits) < seconds + 2


def test_the_user_can_end_the_work_while_the_app_waits(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    office.remote.stay_busy()
    waited: list[float] = []
    access = Access(
        source.id,
        office.world.security,
        should_stop=lambda: len(waited) >= 3,
        sleep=waited.append,
    )
    connector = open_connector(source.kind, source.settings, access)
    with pytest.raises(StoppedError):
        list(connector.list_items())
    connector.close()
    assert len(waited) == 3


def test_a_connection_that_breaks_in_a_file_leaves_no_half_document(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    office.remote.break_off("b.txt")
    report = office.sync(source)
    assert (report.state, report.counts.get("skipped", 0)) == (SyncState.FINISHED, 0)
    assert office.content("b.txt") == text("b.txt")
    assert office.document(office.remote.folder + "b.txt").version == 1


def test_a_service_that_is_away_deletes_nothing(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    office.sync(source)
    office.remote.go_away()
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert "does not answer" in str(report.error)
    assert report.error_next_step
    assert not office.paths(DocumentState.DELETED)
    office.remote.go_away(now=False)
    assert office.sync(source).state == SyncState.FINISHED


def test_a_list_without_its_end_deletes_nothing(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    office.sync(source)
    office.remote.cut_the_list()
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert report.error_next_step
    assert not office.paths(DocumentState.DELETED)


def test_one_file_without_the_right_to_read_does_not_stop_the_others(office: Office) -> None:
    office.put(*NAMES)
    source = office.connect()
    office.remote.deny("b.txt")
    report = office.sync(source)
    assert report.state == SyncState.FINISHED
    assert report.counts["added"] == 3 + office.remote.from_the_start
    refused = office.document(office.remote.folder + "b.txt")
    assert "not allowed" in refused.state_reason or "may not" in refused.state_reason
    office.remote.deny("b.txt", now=False)
    assert office.sync(source).counts["added"] == 1


def test_a_file_that_changes_after_the_list_is_never_a_mix_of_both(office: Office) -> None:
    """Most services give out the file as it is now. Confluence still has the one from the list,
    and then the next sync reads the new one."""
    office.put(*NAMES)
    source = office.connect()
    changed = b"changed after the list, and before the app came to read it."
    office.remote.change_before_reading("b.txt", changed)
    assert office.sync(source).state == SyncState.FINISHED
    first = office.content("b.txt")
    assert first in {changed, text("b.txt")}
    office.sync(source)
    assert office.content("b.txt") == changed
    versions = 1 if first == changed else 2
    assert office.document(office.remote.folder + "b.txt").version == versions


def test_the_source_says_who_made_each_version(office: Office) -> None:
    """Not who made the file first. Somebody else can have changed it since."""
    if not office.remote.names_people:
        pytest.skip("this service names nobody")
    office.remote.work_as("id-1", "Sample Person")
    office.put("a.txt", "b.txt")
    office.remote.work_as("id-2", "Somebody Else")
    office.remote.put("b.txt", b"changed by somebody else")
    source = office.connect()
    access = Access(source.id, office.world.security)
    connector = open_connector(source.kind, source.settings, access)
    try:
        found = {item.name: item.changed_by for item in connector.list_items()}
    finally:
        connector.close()
    assert found["a.txt"] is not None and found["a.txt"].key == "id-1"
    assert found["b.txt"] is not None and found["b.txt"].key == "id-2"
    assert found["b.txt"].name in {"Somebody Else", "Atlassian account id-2"}


def test_a_place_from_the_list_can_be_chosen_and_read(office: Office) -> None:
    office.put("a.txt")
    source = office.connect()
    service = office.world.service
    place = service.list_places(source.id)[0]
    if place.settings is None:  # A site of SharePoint is only a way to its libraries.
        place = service.list_places(source.id, place.id)[0]
    assert place.settings is not None
    service.update_source(source.id, settings={**place.settings, "place": place.name})
    assert service.get_source(source.id).settings["place"] == place.name
    assert office.sync(source).state == SyncState.FINISHED


def test_a_secret_that_is_not_on_this_computer_is_asked_for(office: Office) -> None:
    """For example after the workspace came from another computer."""
    office.put("a.txt")
    source = office.connect()
    for name in office.remote.secrets:
        office.world.security.secrets.delete(secret_name(source.id, name))
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert "is not on this computer" in str(report.error)
    assert "choose Change, and enter" in str(report.error_next_step)


def test_an_address_that_the_user_took_back_is_not_used(office: Office) -> None:
    office.put("a.txt")
    source = office.connect()
    office.sync(source)
    egress = office.world.security.egress
    for rule in egress.rules():
        egress.take_back(rule.id)
    office.remote.reads = []
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert report.error_next_step
    assert not office.paths(DocumentState.DELETED)
    assert office.remote.reads == []


def test_nothing_is_sent_that_could_change_the_source(office: Office) -> None:
    office.put(*NAMES)
    office.sync(office.connect())
    assert getattr(office.remote, "methods", {"GET"}) == {"GET"}
