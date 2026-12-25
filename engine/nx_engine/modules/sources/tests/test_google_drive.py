"""What only Google Drive does. Nothing here ran against a real account."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.connect import KEY_FILE, addresses
from nx_engine.modules.sources.connectors.base import Access, ConnectionProblemError
from nx_engine.modules.sources.connectors.google_drive import GoogleDriveConnector
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.samples import office, pdf
from nx_engine.modules.sources.tests.standin_google import READER, error, key_file
from nx_engine.modules.sources.tests.standin_google_drive import (
    DOCUMENT,
    DRIVE,
    FOLDER,
    MY_DRIVE,
    SHARED,
    SHEET,
    SHORTCUT,
    StandInGoogleDrive,
)


@dataclass
class Google(Company):
    remote: StandInGoogleDrive = field(default_factory=StandInGoogleDrive)

    def connect(self, **settings: Any) -> SourceRow:
        return self.connect_to(
            self.remote.answer,
            "google_drive",
            settings or {"folder": SHARED},
            {KEY_FILE: key_file()},
        )

    def open_as_person(self) -> GoogleDriveConnector:
        class Token:
            def token(self, *, renew: bool = False) -> str:
                return "made-up-token-of-a-person"

            def close(self) -> None: ...

        self.connect()
        self.remote.login.good_tokens.add(Token().token())
        return GoogleDriveConnector(Access("one", self.world.security), Token())

    def shortcut(self, name: str, target: str, kind: str = "text/plain", **more: str) -> str:
        details = {"targetId": target, "targetMimeType": kind, **more}
        return self.remote.add(name, SHORTCUT, shortcutDetails=details)

    def asked_for_content(self, file: str) -> int:
        return sum(
            call.url.path.endswith((f"/{file}/export", f"/{file}"))
            and ("alt=media" in str(call.url) or call.url.path.endswith("/export"))
            for call in self.remote.calls
        )


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> Iterator[Google]:
    google = Google()
    note_waits(google, monkeypatch)
    yield google
    google.world.service.connections.close()


def text(number: int = 0) -> bytes:
    return f"Made-up claim number {number}. The damage was on the left side.".encode()


def test_documents_of_google_come_as_pdf_and_tables_for_excel(google: Google) -> None:
    letter = google.remote.add("Letter 1/2026", DOCUMENT, pdf(["Made-up letter."]))
    google.remote.add("Rates", SHEET, office("xlsx"))
    google.remote.add("Ready.pdf", DOCUMENT, pdf(["Made-up, and it has the ending."]))
    source = google.connect()
    report = google.sync(source)
    assert google.paths() == ["Letter 1_2026.pdf", "Rates.xlsx", "Ready.pdf"]
    document = google.document("Letter 1_2026.pdf")
    assert document.state is not DocumentState.SKIPPED
    assert document.author == "Sample Person"
    assert report.counts["added"] == 3

    google.remote.calls.clear()
    google.remote.write(letter, pdf(["Made-up letter, second try."]))
    assert google.sync(source).counts["changed"] == 1
    assert google.asked_for_content(letter) == 1
    assert google.document("Letter 1_2026.pdf").version == 2


def test_a_document_too_large_to_export_is_skipped_with_the_reason(google: Google) -> None:
    google.remote.add("Handbook", DOCUMENT, b"x" * 10_000_001)
    google.remote.add("a.txt", content=text())
    source = google.connect()
    report = google.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 1)
    document = google.document("Handbook.pdf")
    assert document.state is DocumentState.SKIPPED
    assert "exports a document only up to 10 MB" in document.state_reason
    assert "download it as PDF" in document.state_next_step


def test_a_document_that_changes_during_the_export_is_exported_again(google: Google) -> None:
    letter = google.remote.add("Letter", DOCUMENT, pdf(["First."]))
    source = google.connect()
    asked: list[bool] = []

    def answer(request: httpx.Request) -> httpx.Response:
        found = google.remote.answer(request)
        if request.url.path.endswith("/export") and not asked:
            asked.append(True)
            google.remote.write(letter, pdf(["Second."]))
        return found

    google.world.security.egress.respond = answer
    google.sync(source)
    assert google.asked_for_content(letter) == 2
    digest = google.document("Letter.pdf").digest
    assert google.world.artifacts.files[digest] == pdf(["Second."])


def test_what_google_cannot_export_is_named(google: Google) -> None:
    google.remote.add("Survey", "application/vnd.google-apps.form")
    google.remote.add("New", "application/vnd.google-apps.something-new")
    google.sync(google.connect())
    assert "a form of Google Forms" in google.document("Survey").state_reason
    assert "“something-new” of Google" in google.document("New").state_reason


# Shortcuts


def test_a_shortcut_to_another_drive_is_read_once(google: Google) -> None:
    elsewhere = google.remote.add("Policy.txt", content=text(1), parent=DRIVE)
    google.shortcut("Our policy.txt", elsewhere)
    google.shortcut("The same policy.txt", elsewhere)
    source = google.connect()
    report = google.sync(source)
    assert report.counts["added"] == 1
    assert google.asked_for_content(elsewhere) == 1
    assert google.paths() == ["Our policy.txt"]
    assert "It is read there, once" in google.skipped(report)["The same policy.txt"]

    google.remote.write(elsewhere, text(2))
    assert google.sync(source).counts["changed"] == 1, "a change behind the shortcut is seen"


def test_a_shortcut_to_a_file_in_the_same_folder_is_not_read_again(google: Google) -> None:
    here = google.remote.add("a.txt", content=text(1), parent=google.remote.folder("Deep/Down"))
    google.shortcut("Link to a.txt", here)
    report = google.sync(google.connect())
    assert google.asked_for_content(here) == 1
    assert "also in this source" in google.skipped(report)["Link to a.txt"]


def test_a_shortcut_to_a_file_that_is_not_shared_says_whom_to_ask(google: Google) -> None:
    google.shortcut("Secret.txt", "file-of-somebody-else")
    google.remote.add("a.txt", content=text())
    source = google.connect()
    assert google.sync(source).state == SyncState.FINISHED
    document = google.document("Secret.txt")
    assert "or that the app may not see" in document.state_reason
    assert READER in document.state_next_step

    google.remote.add("Secret.txt", id="file-of-somebody-else", content=text(9), parent=DRIVE)
    assert google.sync(source).counts["added"] == 1


def test_a_shortcut_that_knows_the_key_opens_the_file(google: Google) -> None:
    locked = google.remote.add("Old.txt", content=text(1), parent=DRIVE)
    google.remote.keys[locked] = "0-sample-key"
    google.shortcut("Old.txt", locked, targetResourceKey="0-sample-key")
    assert google.sync(google.connect()).counts["added"] == 1


def test_a_shortcut_to_a_folder_is_not_followed(google: Google) -> None:
    other = google.remote.add("Other", FOLDER, parent=DRIVE)
    google.remote.add("b.txt", content=text(), parent=other)
    google.shortcut("Other folder", other, FOLDER)
    google.shortcut("Up again", SHARED, FOLDER)
    google.remote.add("a.txt", content=text())
    report = google.sync(google.connect())
    assert report.counts["added"] == 1
    assert "outside the chosen folder" in google.skipped(report)["Other folder"]
    assert "also in this source" in google.skipped(report)["Up again"]


# Folders and drives


def test_a_moved_file_and_a_renamed_folder_keep_their_documents(google: Google) -> None:
    inner = google.remote.folder("2026")
    file = google.remote.add("a.txt", content=text(1), parent=inner)
    source = google.connect()
    google.sync(source)
    before = google.document("2026/a.txt").id
    google.remote.files[inner]["name"] = "Year 2026"
    google.sync(source)
    assert google.document("Year 2026/a.txt").id == before
    google.remote.files[file]["parents"] = [SHARED]
    google.sync(source)
    assert google.document("a.txt").id == before
    assert google.asked_for_content(file) == 1


def test_two_files_of_the_same_name_in_one_folder_are_two_documents(google: Google) -> None:
    google.remote.add("a.txt", content=text(1))
    google.remote.add("a.txt", content=text(2))
    source = google.connect()
    assert google.sync(source).counts["added"] == 2
    assert google.paths() == ["a.txt", "a.txt"]
    report = google.sync(source)
    assert report.counts["unchanged"] == 2


def test_a_file_in_the_bin_is_deleted(google: Google) -> None:
    file = google.remote.add("a.txt", content=text(1))
    google.remote.add("b.txt", content=text(2))
    google.remote.add("c.txt", content=text(3))
    source = google.connect()
    google.sync(source)
    google.remote.files[file]["trashed"] = True
    assert google.sync(source).counts["deleted"] == 1


@pytest.mark.parametrize("size", [1, 1000])
def test_a_whole_shared_drive_comes_in_one_list(google: Google, size: int) -> None:
    google.remote.page_size = size
    down = google.remote.folder("Claims/2026", DRIVE)
    google.remote.add("a.txt", content=text(1), parent=down)
    google.remote.add("b.txt", content=text(2), parent=DRIVE)
    source = google.connect(drive=DRIVE)
    google.sync(source)
    assert google.paths() == ["Claims/2026/a.txt", "b.txt"]
    lists = [call.url for call in google.remote.calls if call.url.path.endswith("/files")]
    of_files = [url for url in lists if "permissionIds" not in url.params["fields"]]
    assert len(of_files) == (5 if size == 1 else 2), "one is the check"
    assert len(lists) - len(of_files) == (4 if size == 1 else 1), "who may see them"


def test_one_folder_of_a_shared_drive(google: Google) -> None:
    google.remote.page_size = 1
    down = google.remote.folder("Claims/2026", DRIVE)
    google.remote.add("a.txt", content=text(1), parent=down)
    google.remote.add("b.txt", content=text(2), parent=google.remote.folder("In", down))
    google.remote.add("c.txt", content=text(3), parent=DRIVE)
    google.sync(google.connect(drive=DRIVE, folder=down))
    assert google.paths() == ["In/b.txt", "a.txt"]


def test_folders_that_hold_each_other_do_not_stop_the_list(google: Google) -> None:
    first = google.remote.add("First", FOLDER, parent=DRIVE)
    second = google.remote.add("Second", FOLDER, parent=first)
    google.remote.files[first]["parents"] = [second]
    google.remote.add("a.txt", content=text(1), parent=second)
    google.remote.drives["other"] = "Other"
    source = google.connect(folder=first)
    google.sync(source)
    assert google.paths() == ["Second/a.txt"]


def test_the_places_to_choose_from(google: Google) -> None:
    google.remote.folder("2026/Letters")
    google.remote.folder("In the drive", DRIVE)
    source = google.connect(place="")
    service = google.world.service
    with pytest.raises(ConnectionProblemError, match="No drive or folder is chosen"):
        service.check_source(source.id)
    drive, shared = service.list_places(source.id)
    assert [(p.kind, p.name) for p in (drive, shared)] == [
        ("drive", "Claims team"),
        ("folder", "Claims"),
    ], "a service account has no My Drive that anybody uses"
    assert drive.settings == {"drive": DRIVE, "folder": ""}
    (inner,) = service.list_places(source.id, drive.id)
    assert dict(inner.settings or {})["drive"] == DRIVE
    (year,) = service.list_places(source.id, shared.id)
    (letters,) = service.list_places(source.id, year.id)
    assert (year.name, letters.name) == ("2026", "Letters")
    service.update_source(source.id, settings=dict(letters.settings or {}))
    service.check_source(source.id)


def test_a_person_has_a_drive_of_their_own(google: Google) -> None:
    google.remote.add("a.txt", content=text(1), parent=MY_DRIVE)
    connector = google.open_as_person()
    assert [p.name for p in connector.list_places(None)] == ["My Drive", "Claims team", "Claims"]
    assert connector.list_places(None)[0].settings == {"drive": "", "folder": "root"}


# When Google says no


def test_a_folder_that_is_not_shared_names_the_account_to_share_it_with(google: Google) -> None:
    source = google.connect(folder="folder-of-somebody-else")
    with pytest.raises(ConnectionProblemError, match="may not see it") as found:
        google.world.service.check_source(source.id)
    assert f"the role “Viewer” for {READER}" in found.value.next_step


def test_a_file_that_may_not_be_downloaded_does_not_stop_the_others(google: Google) -> None:
    google.remote.add("a.txt", content=text(1), capabilities={"canDownload": False})
    google.remote.add("b.txt", content=text(2))
    assert google.sync(google.connect()).counts["added"] == 1
    document = google.document("a.txt")
    assert "not allowed to download this file" in document.state_reason
    assert "let viewers download" in document.state_next_step


def test_a_file_with_harmful_software_is_named(google: Google) -> None:
    google.remote.add("a.txt", content=text(1))
    source = google.connect()

    def answer(request: httpx.Request) -> httpx.Response:
        if "alt=media" in str(request.url):
            return error(403, "cannotDownloadAbusiveFile", "made up")
        return google.remote.answer(request)

    google.world.security.egress.respond = answer
    google.sync(source)
    assert "harmful software" in google.document("a.txt").state_reason


def test_a_list_that_google_calls_incomplete_deletes_nothing(google: Google) -> None:
    google.remote.add("a.txt", content=text(1))
    source = google.connect()
    google.sync(source)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json={"files": [], "incompleteSearch": True})
        return google.remote.answer(request)

    google.world.security.egress.respond = answer
    report = google.sync(source)
    assert report.state == SyncState.FAILED
    assert google.document("a.txt").state is not DocumentState.DELETED


def test_the_app_only_asks_for_the_right_to_read(google: Google) -> None:
    google.sync(google.connect())
    assert google.remote.login.granted == ["https://www.googleapis.com/auth/drive.readonly"]
    names = {address.host for address in addresses("google_drive", {"folder": SHARED})}
    assert names == {"www.googleapis.com", "oauth2.googleapis.com"}
