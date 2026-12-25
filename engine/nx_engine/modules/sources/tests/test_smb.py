"""File shares, against a made-up server. ``test_smb_server.py`` speaks with a real one."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.connect import (
    PASSWORD,
    SettingsError,
    addresses,
    check_settings,
    open_connector,
    secret_name,
)
from nx_engine.modules.sources.connectors import smb_share
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    HasPlaces,
    PlaceKind,
    StoppedError,
)
from nx_engine.modules.sources.connectors.smb import (
    LineBrokenError,
    NeverSpokeError,
    RefusedError,
    Status,
)
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests import standin_smb
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_smb import SETTINGS, StandInSmb

SYMLINK, JUNCTION, DFS, DEDUP = 0xA000000C, 0xA0000003, 0x8000000A, 0x80000013


@dataclass
class Office(Company):
    server: StandInSmb = field(default_factory=StandInSmb)

    def connect(self, **settings: Any) -> SourceRow:
        def nobody_asks(_: Any) -> Any:
            raise AssertionError("a file share needs no HTTP")

        secrets = {PASSWORD: standin_smb.PASSWORD}
        return self.connect_to(nobody_asks, "smb", {**SETTINGS, **settings}, secrets)

    def asked(self, start: str) -> list[str]:
        return [question for question in self.server.asked if question.startswith(start)]


@pytest.fixture
def office(monkeypatch: pytest.MonkeyPatch) -> Iterator[Office]:
    office = Office()
    note_waits(office, monkeypatch)
    monkeypatch.setattr(smb_share, "connect", office.server.connect)
    yield office


def text(number: int = 0) -> bytes:
    return f"Made-up claim number {number}. The damage was on the left side.".encode()


# Settings


@pytest.mark.parametrize(
    ("typed", "host", "port", "share", "folder", "kept"),
    [
        (r"\\files\claims", "files", 445, "claims", "", r"\\files\claims"),
        ("//Files.Example/claims/", "files.example", 445, "claims", "", r"\\files.example\claims"),
        (r"files\claims\2026\May", "files", 445, "claims", "2026/May", r"\\files\claims"),
        (r"\\files\50% off", "files", 445, "50% off", "", r"\\files\50% off"),
        ("smb://files/My%20Claims/a", "files", 445, "My Claims", "a", "smb://files/My%20Claims"),
        ("smb://files:4450/claims", "files", 4450, "claims", "", "smb://files:4450/claims"),
        ("smb://[fd00::1]/claims", "fd00::1", 445, "claims", "", "smb://[fd00::1]/claims"),
        (r"\\files\accounts$", "files", 445, "accounts$", "", r"\\files\accounts$"),
    ],
)
def test_the_address_is_read_the_way_people_write_it(
    typed: str, host: str, port: int, share: str, folder: str, kept: str
) -> None:
    settings: Any = check_settings("smb", {**SETTINGS, "address": f" {typed} "})
    assert (settings.host, settings.port, settings.share) == (host, port, share)
    assert (settings.folder, settings.address) == (folder, kept)
    again: Any = check_settings("smb", settings.model_dump())
    assert again == settings
    (address,) = addresses("smb", settings.model_dump())
    assert (address.host, address.port, address.internal) == (host, port, True)


@pytest.mark.parametrize(
    "address",
    [
        "", "files", r"\\files", "smb://files", "smb://ann:secret@files/claims", "smb://files:0/a",
        "smb://files:99999/a", "https://files/claims", r"\\files\a:b", "smb://files/a%2Fb",
    ],
)  # fmt: skip
def test_what_is_not_the_address_of_a_share_is_refused(address: str) -> None:
    with pytest.raises(SettingsError):
        check_settings("smb", {**SETTINGS, "address": address})


def test_other_settings_are_checked() -> None:
    for wrong in ({"user": ""}, {"user": "a/b"}, {"folder": "a/../b"}, {"password": "x"}):
        with pytest.raises(SettingsError):
            check_settings("smb", {**SETTINGS, **wrong})
    settings: Any = check_settings("smb", {**SETTINGS, "folder": "\\2026\\May\\"})
    assert settings.folder == "2026/May"
    chosen = {**SETTINGS, "address": r"\\files\claims\old", "folder": "new"}
    settings = check_settings("smb", chosen)
    assert settings.folder == "new"


# What a sync finds


def test_a_sync_reads_the_files_and_the_next_one_only_what_changed(office: Office) -> None:
    server = office.server
    strange = "Größe & Maß #1/claim “A” 50% + more.txt"
    server.put(strange, text(1))
    server.put("b.txt", text(2))
    server.put("in/deep/c.txt", text(3))
    source = office.connect()
    report = office.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 3)
    assert office.document(strange).modified_at is not None

    server.asked.clear()
    server.put("b.txt", text(20))
    server.delete("in/deep/c.txt")
    server.put("d.txt", text(4))
    report = office.sync(source)
    assert (report.counts["added"], report.counts["changed"], report.counts["deleted"]) == (1, 1, 1)
    assert office.document("b.txt").version == 2
    assert not office.asked(f"open {strange}")
    assert office.document("in/deep/c.txt").state is DocumentState.DELETED


def test_a_file_that_moved_is_the_same_document(office: Office) -> None:
    office.server.put("in/a.txt", text(1))
    source = office.connect()
    office.sync(source)
    before = office.document("in/a.txt").id
    office.server.move("in/a.txt", "done/a.txt")
    office.sync(source)
    assert office.document("done/a.txt").id == before


def test_only_the_chosen_folder_is_read(office: Office) -> None:
    for path in ("2026/May/a.txt", "2026/June/b.txt", "c.txt"):
        office.server.put(path, text(len(path)))
    office.sync(office.connect(folder="2026/May"))
    assert office.paths() == ["a.txt"]
    assert "open 2026/May/a.txt" in office.server.asked


def test_what_is_no_document_is_named_and_not_opened(office: Office) -> None:
    server = office.server
    server.put("a.txt", text(1))
    server.put("~$a.docx", b"open now")
    server.put("empty.txt", b"")
    server.put("tiered.pdf", text(2), attributes=0x400000)
    server.put("far.pdf", text(3), tag=SYMLINK)
    server.put("bad\ud800.pdf", text(4))
    server.put("without copies.txt", text(5), tag=DEDUP, attributes=0x400)
    for name in ("#recycle", "@Recently-Snapshot", "~snapshot", ".Trash", "$RECYCLE.BIN"):
        server.put(f"{name}/old.txt", text(6))
    server.put("mounted/b.txt", text(7))
    server.add_folder("mounted", tag=JUNCTION)
    server.put("elsewhere/c.txt", text(8))
    server.add_folder("elsewhere", tag=DFS)

    report = office.sync(office.connect())
    skipped = office.skipped(report)
    assert report.counts["added"] == 2
    assert office.document("without copies.txt").digest is not None
    links = {path for path, why in skipped.items() if "is a link to another place" in why}
    assert links == {"far.pdf", "mounted", "elsewhere"}
    system = {path for path, why in skipped.items() if "hidden, temporary or system" in why}
    assert system == {
        "~$a.docx", "#recycle", "@Recently-Snapshot", "~snapshot", ".Trash", "$RECYCLE.BIN",
    }  # fmt: skip
    assert "in an archive" in skipped["tiered.pdf"]
    assert skipped["empty.txt"] == "The file is empty."
    assert "characters that are not allowed" in skipped["bad?.pdf"]
    assert not any("old.txt" in asked or "/b.txt" in asked for asked in server.asked)


def test_a_folder_that_is_inside_itself_is_opened_once(office: Office) -> None:
    """Samba follows a link itself, and shows the folder that it leads to as a real one."""
    server = office.server
    server.put("claims/a.txt", text(1))
    claims = server.folders["claims"]
    server.add_folder("claims/again", number=claims.number, created_at=claims.created_at)
    report = office.sync(office.connect())
    assert office.paths() == ["claims/a.txt"]
    assert "also in this source" in office.skipped(report)["claims/again"]
    assert "list claims/again" not in server.asked


def test_a_folder_without_the_right_to_open_it_does_not_stop_the_others(office: Office) -> None:
    office.server.put("open/a.txt", text(1))
    office.server.put("closed/b.txt", text(2))
    office.server.refused["closed"] = Status.ACCESS_DENIED
    report = office.sync(office.connect())
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 1)
    assert office.skipped(report)["closed"] == "The app is not allowed to open this folder."


def test_a_folder_that_the_server_cannot_list_deletes_nothing(office: Office) -> None:
    office.server.put("a.txt", text(1))
    office.server.put("in/b.txt", text(2))
    source = office.connect()
    office.sync(source)
    office.server.refused["in"] = 0xC0000032
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert r"cannot list “\\files\claims\in”" in str(report.error)
    assert "0xC0000032" in str(report.error)
    assert office.document("in/b.txt").state is not DocumentState.DELETED


@pytest.mark.parametrize(
    ("status", "why"),
    [
        (Status.ACCESS_DENIED, "is not allowed to read this file"),
        (Status.SHARING_VIOLATION, "Another program has the file open"),
        (Status.VIRUS_INFECTED, "found harmful software"),
        (Status.STOPPED_ON_SYMLINK, "is a link to another place"),
        (Status.FILE_IS_OFFLINE, "in an archive"),
        (0xC000003E, "reports the error 0xC000003E"),
    ],
)
def test_one_file_that_the_server_refuses_does_not_stop_the_others(
    office: Office, status: int, why: str
) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        office.server.put(name, text(ord(name[0])))
    office.server.refused["b.txt"] = status
    source = office.connect()
    report = office.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 2)
    assert why in office.skipped(report)["b.txt"]
    del office.server.refused["b.txt"]
    if status not in {Status.STOPPED_ON_SYMLINK, Status.VIRUS_INFECTED}:
        assert office.sync(source).counts["added"] == 1


def test_a_right_to_see_the_names_alone_is_said_once(office: Office) -> None:
    for number in range(9):
        office.server.put(f"{number}.txt", text(number))
        office.server.refused[f"{number}.txt"] = Status.ACCESS_DENIED
    source = office.connect()
    with pytest.raises(ConnectionProblemError, match="may see the names of the files") as found:
        office.world.service.check_source(source.id)
    assert found.value.code == "sources.not_allowed"
    assert len(office.asked("open")) == 3


# Slow, or broken


def test_a_connection_that_drops_goes_on_where_it_was(office: Office) -> None:
    """“The file share is slow or drops the connection: the sync resumes.”"""
    server = office.server
    for name in ("a.txt", "b.txt", "c.txt"):
        server.put(name, text(ord(name[0])))
    source = office.connect()
    server.breaks = [("b.txt", 32), ("b.txt", 48)]
    report = office.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 3)
    assert office.world.artifacts.files[office.document("b.txt").digest] == text(ord("b"))
    # What was read before is not read again, and neither are the other files.
    asked = [int(question.split()[-1]) for question in office.asked("read b.txt")]
    assert asked == [0, 16, 32, 48]
    assert len(office.asked("connect")) == 3
    assert [round(seconds, 1) for seconds in office.waits[:2]] == [0.5, 0.5]


def test_a_file_that_changes_while_the_connection_is_gone_is_read_from_its_start(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = office.server
    server.put("a.txt", text(1))
    source = office.connect()
    server.breaks = [("a.txt", 32)]

    def sleep(_: float) -> None:
        if server.files["a.txt"].content == text(1):
            server.put("a.txt", text(2))

    real = Access

    def access(*args: Any, **values: Any) -> Access:
        return real(*args, **{**values, "sleep": sleep})

    monkeypatch.setattr("nx_engine.modules.sources.connections.Access", access)
    report = office.sync(source)
    assert report.counts["added"] == 1
    assert office.world.artifacts.files[office.document("a.txt").digest] == text(2)


def test_a_break_in_the_list_loses_no_file(office: Office) -> None:
    server = office.server
    server.put("a.txt", text(1))
    server.put("in/b.txt", text(2))
    server.put("in/deep/c.txt", text(3))
    server.breaks = [("in", -1), ("in/deep", -1)]
    assert office.sync(office.connect()).counts["added"] == 3
    assert len(office.asked("connect")) == 3


def test_a_server_that_starts_again_is_waited_for(office: Office) -> None:
    office.server.put("a.txt", text(1))
    source = office.connect()
    office.server.before_connecting = [
        None,
        LineBrokenError(),
        RefusedError(Status.NO_LOGON_SERVERS),
        RefusedError(Status.TOO_MANY_SESSIONS),
    ]
    office.server.breaks = [("a.txt", 16)]
    assert office.sync(source).counts["added"] == 1
    # 1, 2, 4 and 8 seconds, and a part of a second each.
    assert 15 <= sum(office.waits) < 19


def test_a_server_that_forgot_the_app_is_connected_again(office: Office) -> None:
    server = office.server
    server.put("a.txt", text(1))
    source = office.connect()
    server.refused["a.txt"] = Status.NETWORK_SESSION_EXPIRED
    real = server.connect

    def connect(access: Access, **values: Any) -> Any:
        if len(office.asked("connect")) == 1:
            server.refused.clear()
        return real(access, **values)

    smb_share.connect = connect  # type: ignore[assignment]
    assert office.sync(source).counts["added"] == 1


def test_a_server_that_goes_away_keeps_what_was_read_and_deletes_nothing(office: Office) -> None:
    server = office.server
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        server.put(name, text(ord(name[0])))
    source = office.connect()
    real = server.breaks_now

    def breaks_now(path: str, place: int) -> bool:
        server.is_down = server.is_down or (path == "c.txt" and place > 0)
        return real(path, place)

    server.breaks_now = breaks_now  # type: ignore[method-assign]
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert r"The file server of \\files\claims does not answer." in str(report.error)
    assert office.paths(DocumentState.STORED) == ["a.txt", "b.txt"]

    server.breaks_now, server.is_down = real, False  # type: ignore[method-assign]
    server.asked.clear()
    report = office.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 2)
    assert not office.asked("read a.txt") and not office.asked("read b.txt")


def test_one_file_that_always_breaks_the_connection_is_left_out(office: Office) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        office.server.put(name, text(ord(name[0])))
    office.server.breaks = [("b.txt", 32)] * 6
    source = office.connect()
    report = office.sync(source)
    assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 2)
    assert "connection broke" in office.skipped(report)["b.txt"]
    assert office.sync(source).counts["added"] == 1


def test_a_server_that_breaks_at_each_file_is_not_asked_for_all_of_them(office: Office) -> None:
    for number in range(20):
        office.server.put(f"{number:02}.txt", text(number))
        office.server.breaks += [(f"{number:02}.txt", 16)] * 6
    report = office.sync(office.connect())
    assert report.state == SyncState.FAILED
    assert "does not answer" in str(report.error)
    assert not office.asked("open 05.txt")


def test_the_user_can_stop_while_the_app_waits(office: Office) -> None:
    office.server.is_down = True
    source = office.connect()
    row = office.world.service.get_source(source.id)
    waited: list[float] = []
    access = Access(
        source.id,
        office.world.security,
        should_stop=lambda: len(waited) >= 3,
        sleep=waited.append,
    )
    connector = open_connector("smb", row.settings, access)
    with pytest.raises(StoppedError):
        next(iter(connector.list_items()))
    assert len(waited) == 3


# Signing in


@pytest.mark.parametrize(
    ("answer", "code", "words"),
    [
        (Status.LOGON_FAILURE, "keys_not_valid", "does not accept the user or the password"),
        (Status.PASSWORD_MUST_CHANGE, "keys_not_valid", "is not valid any more"),
        (Status.ACCOUNT_LOCKED_OUT, "keys_not_valid", "has locked this user"),
        (Status.ACCOUNT_DISABLED, "keys_not_valid", "is switched off"),
        (Status.INVALID_WORKSTATION, "keys_not_valid", "sign in from this computer"),
        (Status.NTLM_BLOCKED, "sign_in_not_possible", "Kerberos"),
        (Status.BAD_NETWORK_NAME, "place_not_found", r"has no share \\files\claims"),
        (Status.ACCESS_DENIED, "not_allowed", r"may not open the share \\files\claims"),
        (0xC00000E5, "connection", "0xC00000E5"),
    ],
)
def test_a_sign_in_that_fails_is_explained_and_not_tried_again(
    office: Office, answer: int, code: str, words: str
) -> None:
    source = office.connect()
    office.server.before_connecting = [RefusedError(answer)]
    with pytest.raises(ConnectionProblemError) as found:
        office.world.service.check_source(source.id)
    assert found.value.code == f"sources.{code}"
    assert words in found.value.detail
    assert found.value.next_step
    assert office.server.asked == ["connect"], "a second try can lock the user"


def test_a_server_that_only_knows_the_old_smb_is_explained(office: Office) -> None:
    source = office.connect()
    office.server.before_connecting = [NeverSpokeError() for _ in range(6)]
    with pytest.raises(ConnectionProblemError, match="before the sign-in") as found:
        office.world.service.check_source(source.id)
    assert "SMB 2 or newer" in found.value.next_step


def test_a_missing_password_is_asked_for(office: Office) -> None:
    source = office.connect()
    office.world.security.secrets.delete(secret_name(source.id, PASSWORD))
    with pytest.raises(ConnectionProblemError, match="The password of this source is not on"):
        office.world.service.check_source(source.id)


def test_a_share_on_the_internet_has_to_be_encrypted(office: Office) -> None:
    office.world.service.check_source(office.connect().id)
    away = office.connect(address=r"\\company.file.core.windows.net\claims", at="internet")
    office.world.service.check_source(away.id)
    assert office.server.encrypted == [False, True]


# Places


def test_the_folder_can_be_chosen_from_a_list(office: Office) -> None:
    server = office.server
    server.put("contracts/2026/a.txt", text(1))
    server.put("contracts/2025/b.txt", text(2))
    server.put("Übersicht/c.txt", text(3))
    server.put("#recycle/d.txt", text(4))
    service, source = office.world.service, office.connect()
    (share,) = service.list_places(source.id)
    assert (share.kind, share.name) == (PlaceKind.SHARE, "claims")
    inside = service.list_places(source.id, share.id)
    assert [place.name for place in inside] == ["contracts", "Übersicht"]
    assert [p.name for p in service.list_places(source.id, share.id, "uber")] == []
    assert [p.name for p in service.list_places(source.id, share.id, "über")] == ["Übersicht"]
    years = service.list_places(source.id, inside[0].id)
    assert [place.name for place in years] == ["2025", "2026"]
    assert years[1].settings is not None
    service.update_source(source.id, settings={**source.settings, **years[1].settings})
    office.sync(service.get_source(source.id))
    assert office.paths() == ["a.txt"]


def test_who_may_only_see_one_folder_can_choose_in_it(office: Office) -> None:
    office.server.put("contracts/2026/a.txt", text(1))
    office.server.refused[""] = Status.ACCESS_DENIED
    source = office.connect(folder="contracts")
    office.server.refused = {"": Status.ACCESS_DENIED}
    connector = open_connector(
        "smb", source.settings, Access(source.id, office.world.security, sleep=office.waits.append)
    )
    assert isinstance(connector, HasPlaces)
    (place,) = connector.list_places(None)
    assert (place.kind, place.name, place.settings) == (
        PlaceKind.FOLDER, "contracts", {"folder": "contracts"},
    )  # fmt: skip
    assert [found.name for found in connector.list_places(place.id)] == ["2026"]
