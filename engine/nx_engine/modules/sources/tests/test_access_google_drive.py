"""Who may see the files in a made-up Google Drive. Every person and address is made up, and
nothing here ran against a real account."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.sources import AccessState, DocumentAccess, GranteeKind
from nx_engine.modules.sources.tests.standin_google import error
from nx_engine.modules.sources.tests.standin_google_drive import DRIVE, FOLDER, SHARED
from nx_engine.modules.sources.tests.test_google_drive import Google, google

__all__ = ["google"]

APP = {"id": "p0", "type": "user", "role": "reader", "emailAddress": "app@made-up.example"}
ANA = {
    "id": "p1",
    "type": "user",
    "role": "writer",
    "displayName": "Ana Novak",
    "emailAddress": "Ana@company.example",
}
TEAM = {
    "id": "p2",
    "type": "group",
    "role": "reader",
    "displayName": "Claims team",
    "emailAddress": "claims@company.example",
}
COMPANY = {
    "id": "p3",
    "type": "domain",
    "role": "reader",
    "displayName": "Company",
    "domain": "company.example",
}
COMPANY_WITH_LINK = {**COMPANY, "id": "p4", "allowFileDiscovery": False}
ANYBODY_WITH_LINK = {"id": "p5", "type": "anyone", "role": "reader", "allowFileDiscovery": False}
WHO_LEFT = {**ANA, "id": "p6", "displayName": "Cora Diaz", "deleted": True}
UNTIL_JANUARY = {**ANA, "id": "p7", "expirationTime": "2026-01-31T00:00:00Z"}
ONLY_THE_NAME = {**ANA, "id": "p8", "view": "metadata"}


def access(google: Google, path: str) -> DocumentAccess:
    id_ = google.document(path).id
    return google.world.service.get_access([id_])[id_]


def shown(google: Google, path: str) -> set[tuple[str, str]]:
    found = access(google, path)
    assert found.state is AccessState.KNOWN, found.note
    [gate] = found.gates
    return {(it.grantee.name, it.through or it.origin.value) for it in gate}


def test_a_shared_folder_brings_its_permissions_with_the_list(google: Google) -> None:
    remote = google.remote
    remote.share(SHARED, APP, TEAM)
    remote.add("plain.txt", content=b"1")
    remote.share(remote.add("own.txt", content=b"2"), ANA, COMPANY_WITH_LINK)
    remote.share(remote.add("left.txt", content=b"3"), WHO_LEFT, UNTIL_JANUARY, ONLY_THE_NAME)
    remote.share(remote.add("open.txt", content=b"4"), COMPANY, ANYBODY_WITH_LINK)
    google.sync(google.connect())

    above = {("app@made-up.example", "above"), ("Claims team", "above")}
    assert shown(google, "plain.txt") == above
    assert shown(google, "own.txt") == above | {
        ("Ana Novak", "document"),
        ("Everybody at company.example", "link"),
    }
    assert shown(google, "left.txt") == above | {("Cora Diaz", "document")}
    assert shown(google, "open.txt") == above | {
        ("Everybody at company.example", "document"),
        ("Everybody, also without signing in", "link"),
    }
    [gate] = access(google, "left.txt").gates
    assert [it.grantee.name for it in gate if it.grantee.is_gone] == ["Cora Diaz"]
    [gate] = access(google, "own.txt").gates
    logins = {it.grantee.name: (it.grantee.kind, it.grantee.login) for it in gate}
    assert logins["Ana Novak"] == (GranteeKind.PERSON, "ana@company.example")
    assert logins["Claims team"] == (GranteeKind.GROUP, "claims@company.example")
    assert logins["Everybody at company.example"] == (GranteeKind.COMPANY, None)
    assert not [call for call in remote.calls if call.url.path.endswith("/permissions")]


def test_a_shared_drive_is_asked_once_for_files_with_the_same_people(google: Google) -> None:
    remote = google.remote
    remote.share(DRIVE, APP, TEAM)
    folder = remote.add("Reports", FOLDER, parent=DRIVE)
    remote.share(folder, ANA)
    for number in range(20):
        remote.add(f"{number}.txt", parent=folder, content=f"file {number}".encode())
    remote.share(remote.add("more.txt", parent=folder, content=b"more"), COMPANY)
    source = google.connect(drive=DRIVE, folder="")
    google.sync(source)

    team = {("app@made-up.example", "place"), ("Claims team", "place"), ("Ana Novak", "Reports")}
    assert shown(google, "Reports/7.txt") == team
    assert shown(google, "Reports/more.txt") == team | {
        ("Everybody at company.example", "document")
    }
    asked = [call for call in remote.calls if call.url.path.endswith("/permissions")]
    assert len(asked) == 2

    # Only the permissions change, so no content is read again.
    remote.calls.clear()
    remote.share(folder)
    report = google.sync(source)
    # The one that the whole company may see lost nobody.
    assert (report.counts["access"], report.counts["narrowed"]) == (20, 20)
    assert not [call for call in remote.calls if "alt=media" in str(call.url)]


def test_google_shows_nothing_to_somebody_who_may_not_share(google: Google) -> None:
    for name, more in (("mine.txt", {}), ("ours.txt", {"parent": DRIVE})):
        google.remote.add(name, content=b"1", **more)
    google.remote.share(DRIVE, TEAM)
    google.remote.share(SHARED, TEAM)
    google.remote.may_share = False
    google.sync(google.connect())
    found = access(google, "mine.txt")
    assert found.state is AccessState.UNKNOWN
    assert found.note is not None
    assert "share" in found.note


def test_a_shortcut_shows_who_may_see_its_file(google: Google) -> None:
    elsewhere = google.remote.add("Elsewhere", FOLDER, parents=[])
    target = google.remote.add("real.txt", parent=elsewhere, content=b"1")
    google.remote.share(target, ANA)
    google.shortcut("link.txt", target)
    google.sync(google.connect())
    [path] = google.paths()
    assert shown(google, path) == {("Ana Novak", "document")}


def test_what_was_known_stays_when_google_is_broken(google: Google, monkeypatch: Any) -> None:
    google.remote.add("a.txt", parent=DRIVE, content=b"1")
    google.remote.share(DRIVE, TEAM)
    source = google.connect(drive=DRIVE, folder="")
    google.sync(source)
    before = access(google, "a.txt")
    answer = google.remote.answer

    def broken(request: Any) -> Any:
        if request.url.path.endswith("/permissions"):
            return error(500, "backendError", "made up")
        return answer(request)

    google.world.security.egress.respond = broken
    report = google.sync(source)
    assert report.state == "finished"
    assert access(google, "a.txt") == before
    assert google.world.service.sharing.overview(source.id).problem is not None
