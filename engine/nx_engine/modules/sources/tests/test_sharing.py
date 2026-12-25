"""What a person enters about who may see the documents, and what the app does with it."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.security import DirectoryGroup
from nx_engine.contracts.sources import (
    AccessState,
    DocumentFilter,
    DocumentNotFoundError,
    DocumentState,
    GranteeKind,
    GrantOrigin,
)
from nx_engine.modules.sources.access import covers
from nx_engine.modules.sources.forget import delete_project_data
from nx_engine.modules.sources.models import AccessRow, IdentityRow
from nx_engine.modules.sources.sharing import (
    MOST_ENTRIES,
    Audience,
    Entered,
    IdentityNotFoundError,
    SharingError,
)
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.shelf import Shelf
from nx_engine.modules.sources.tests.test_access_sharepoint import (
    ANA,
    CLAIMS,
    Office,
    office,
)

__all__ = ["office"]


@pytest.fixture
def shelf() -> Shelf:
    return Shelf()


def state_of(shelf: Shelf, path: str) -> AccessState:
    id_ = shelf.document(path).id
    return shelf.service.get_access([id_])[id_].state


def told(shelf: Shelf | Office) -> list[tuple[Any, Any]]:
    published = shelf.world.events.published
    found = [
        (data["document_id"], data["narrowed"])
        for _, data in published
        if data.get("kind") == "audience_changed"
    ]
    published.clear()
    return found


class MadeUpDirectory:
    def find(self, logins: Collection[str]) -> Mapping[str, str]:
        there = {"ana.novak@contoso.example": "Ana Novak", "owners-of-claims": "Claims Owners"}
        return {login: name for login, name in there.items() if login in logins}

    def groups(self) -> Sequence[DirectoryGroup]:
        return [DirectoryGroup(login="owners-of-claims", name="claims owners")]


# How two lists compare


def gate(*names: str) -> list[dict[str, str]]:
    kinds = {"everybody": GranteeKind.ANYONE, "company": GranteeKind.COMPANY}
    return [{"who": it, "kind": kinds.get(it, GranteeKind.PERSON)} for it in names]


@pytest.mark.parametrize(
    ("new", "old", "expected"),
    [
        ([gate("a", "b")], [gate("a")], True),
        ([gate("a")], [gate("a", "b")], False),
        ([gate("company")], [gate("a", "b")], True),
        ([gate("company")], [gate("everybody")], False),
        ([gate("everybody")], [gate("company")], True),
        ([gate("a"), gate("b")], [gate("a")], False),
        ([gate("a")], [gate("a"), gate("b")], True),
        ([gate("a", "b"), gate("c", "d")], [gate("a"), gate("c")], True),
        (None, [gate("a")], False),
        ([gate("a")], None, True),
        ([gate()], None, True),
        (None, None, True),
    ],
)
def test_whether_a_list_lets_the_same_people_in(new: Any, old: Any, expected: bool) -> None:
    assert covers(new, old) is expected


# Sources that do not say it


def test_a_folder_says_nothing_so_its_documents_count_as_restricted(shelf: Shelf) -> None:
    shelf.put("a.txt", "Made up.")
    shelf.sync()
    id_ = shelf.document("a.txt").id
    found = shelf.service.get_access([id_])[id_]
    assert (found.state, found.gates, found.checked_at) == (AccessState.UNKNOWN, (), None)
    assert found.note == "Nobody has said yet who may see the documents of this source."
    overview = shelf.service.sharing.overview(shelf.source_id)
    assert (overview.source_tells, overview.needs_an_answer, overview.unknown) == (False, True, 1)


def test_what_a_person_enters_counts_for_all_documents_also_later_ones(shelf: Shelf) -> None:
    shelf.put("a.txt", "Made up.")
    shelf.sync()
    told(shelf)
    sharing = shelf.service.sharing
    sharing.enter(
        shelf.source_id,
        Entered.checked(Audience.CHOSEN, [" Ana.Novak@Company.example "], ["Claims handlers"]),
    )
    assert told(shelf) == [(shelf.document("a.txt").id, False)]
    shelf.put("b.txt", "Made up as well.")
    shelf.sync()
    ids = [shelf.document(path).id for path in ("a.txt", "b.txt")]
    for found in shelf.service.get_access(ids).values():
        assert found.state is AccessState.BY_HAND
        [passes] = found.gates
        assert {(it.grantee.login, it.origin) for it in passes} == {
            ("ana.novak@company.example", GrantOrigin.BY_HAND),
            ("Claims handlers", GrantOrigin.BY_HAND),
        }
    overview = sharing.overview(shelf.source_id)
    assert (overview.by_hand, overview.unknown, overview.needs_an_answer) == (2, 0, False)
    assert overview.people == ("ana.novak@company.example",)

    [entry] = [
        entry
        for entry in shelf.world.security.audit.entries
        if entry.action == "sources.access_entered"
    ]
    assert entry.details["new_audience"] == "chosen"
    assert entry.details["old_audience"] == "not_said"


def test_only_the_people_of_the_project(shelf: Shelf) -> None:
    shelf.put("a.txt", "Made up.")
    shelf.sync()
    shelf.service.sharing.enter(shelf.source_id, Entered.checked(Audience.PROJECT))
    id_ = shelf.document("a.txt").id
    found = shelf.service.get_access([id_])[id_]
    assert (found.state, found.gates) == (AccessState.BY_HAND, ((),))


def test_fewer_people_by_hand_mark_the_documents_until_all_have_access_again(
    shelf: Shelf,
) -> None:
    shelf.put("a.txt", "Made up.")
    shelf.sync()
    sharing = shelf.service.sharing
    sharing.enter(shelf.source_id, Entered.checked(Audience.COMPANY))
    told(shelf)
    sharing.enter(shelf.source_id, Entered.checked(Audience.CHOSEN, groups=["Claims"]))
    assert [narrowed for _, narrowed in told(shelf)] == [True]
    [marked], _ = sharing.narrowed("project-1")
    assert marked.lost == ("Everybody in the company",)
    sharing.enter(shelf.source_id, Entered.checked(Audience.CHOSEN, groups=["Claims", "HR"]))
    assert sharing.narrowed("project-1")[0], "the company still has no access"
    sharing.enter(shelf.source_id, Entered.checked(Audience.NOT_SAID))
    assert state_of(shelf, "a.txt") is AccessState.UNKNOWN
    assert sharing.narrowed("project-1")[0]
    sharing.enter(shelf.source_id, Entered.checked(Audience.COMPANY))
    assert sharing.narrowed("project-1") == ([], None)


def test_a_person_takes_a_document_off_the_list(shelf: Shelf) -> None:
    for name in ("a.txt", "b.txt"):
        shelf.put(name, f"Made up, {name}.")
    shelf.sync()
    sharing = shelf.service.sharing
    sharing.enter(shelf.source_id, Entered.checked(Audience.COMPANY))
    looked_too_early = shelf.world.clock()
    shelf.world.clock.time += timedelta(hours=1)
    sharing.enter(shelf.source_id, Entered.checked(Audience.CHOSEN, groups=["Claims", "HR"]))
    ids = [shelf.document("a.txt").id]
    now = shelf.world.clock()
    assert sharing.settle("project-1", ids, "Looked at it", looked_too_early) == 0
    assert sharing.settle("another-project", ids, "Looked at it", now) == 0
    with pytest.raises(SharingError):
        sharing.settle("project-1", ids, " ", now)
    assert sharing.settle("project-1", ids, " Trained again without it ", now) == 1
    assert [it.name for it in sharing.narrowed("project-1")[0]] == ["b.txt"]
    entry = shelf.world.security.audit.entries[-1]
    assert (entry.action, entry.details["reason"]) == (
        "sources.narrowing_settled",
        "Trained again without it",
    )
    # Somebody else loses the access, so it is there again.
    sharing.enter(shelf.source_id, Entered.checked(Audience.CHOSEN, groups=["Claims"]))
    assert {it.name: it.lost for it in sharing.narrowed("project-1")[0]} == {
        "a.txt": ("HR",),
        "b.txt": ("Everybody in the company",),
    }


def test_the_documents_that_nobody_knows_about_can_be_listed(shelf: Shelf) -> None:
    shelf.put("a.txt", "Made up.")
    shelf.sync()

    def listed(is_known: bool) -> list[tuple[str, bool]]:
        wanted = DocumentFilter(is_access_known=is_known)
        found = shelf.service.list_documents(wanted).items
        return [(doc.name, doc.is_access_known) for doc in found]

    assert (listed(False), listed(True)) == ([("a.txt", False)], [])
    shelf.service.sharing.enter(shelf.source_id, Entered.checked(Audience.PROJECT))
    assert (listed(False), listed(True)) == ([], [("a.txt", True)])


def test_a_file_in_an_archive_is_seen_by_whoever_sees_the_archive(office: Office) -> None:
    archive = office.remote.add(None, "all.zip", samples.zip_file({"in/a.txt": b"made up"}))
    office.remote.share(archive, ANA)
    office.sync(office.connect())
    assert ("Ana Novak", "document") in office.shown("all.zip/in/a.txt")


@pytest.mark.parametrize(
    ("people", "groups", "said"),
    [
        ([], [" "], "No person and no group"),
        (["Ana Novak"], [], "not an email address"),
        (["ana@", "x"], [], "not an email address"),
        ([], [f"group {number}" for number in range(MOST_ENTRIES + 1)], "more than"),
    ],
)
def test_what_cannot_be_entered(people: list[str], groups: list[str], said: str) -> None:
    with pytest.raises(SharingError) as refused:
        Entered.checked(Audience.CHOSEN, people, groups)
    assert said in refused.value.detail


# Sources that say it


def test_what_a_person_entered_fills_the_gaps_of_a_source_that_says_it(office: Office) -> None:
    remote = office.remote
    remote.share(remote.add(None, "a.txt", b"1"), CLAIMS)
    source = office.connect()
    office.sync(source)
    office.world.service.sharing.enter(source.id, Entered.checked(Audience.COMPANY))
    assert office.access("a.txt").state is AccessState.KNOWN, "what the source says counts first"

    for entries in (it.permissions for it in remote.items.values() if it.permissions):
        entries[:] = [entry for entry in entries if entry["roles"] != ["owner"]]
    office.sync(source)
    assert office.access("a.txt").state is AccessState.BY_HAND


def test_a_document_that_is_not_there(shelf: Shelf) -> None:
    with pytest.raises(DocumentNotFoundError):
        shelf.service.get_access(["not-there"])
    assert shelf.service.get_access([]) == {}


def test_a_deleted_document_keeps_the_last_answer(office: Office) -> None:
    file = office.remote.add(None, "a.txt", b"1")
    office.remote.share(file, CLAIMS)
    source = office.connect()
    office.sync(source)
    before = office.access("a.txt")
    office.remote.delete(file)
    office.sync(source)
    assert office.document("a.txt").state is DocumentState.DELETED
    assert office.access("a.txt") == before


# Who somebody is


def test_a_group_of_the_site_is_matched_by_a_person(office: Office) -> None:
    office.remote.share(office.remote.add(None, "a.txt", b"1"), ANA)
    source = office.connect()
    office.sync(source)
    sharing = office.world.service.sharing
    told(office)
    [owners], _ = sharing.identities(source.id, only_open=True)
    assert (owners.grantee.name, owners.is_there) == ("Claims Owners", None)
    assert sharing.overview(source.id).open_matches == 1

    matched = sharing.match(owners.grantee.id, " owners-of-claims ")
    assert matched.grantee.login == "owners-of-claims"
    assert matched.matched_by is not None
    assert len(told(office)) == 1, "the audience of what was made from it is another one"
    assert sharing.overview(source.id).open_matches == 0
    [gate] = office.access("a.txt").gates
    assert {it.grantee.login for it in gate} == {"owners-of-claims", "ana.novak@contoso.example"}
    assert office.world.security.audit.entries[-1].action == "sources.identity_matched"

    office.sync(source)
    assert sharing.overview(source.id).open_matches == 0, "a sync keeps what a person said"

    nobody = sharing.match(owners.grantee.id, None)
    assert nobody.grantee.login is None
    assert sharing.overview(source.id).open_matches == 0
    assert told(office)[0][1] is True
    sharing.match(owners.grantee.id, None, undo=True)
    assert sharing.overview(source.id).open_matches == 1


def test_the_login_service_of_the_company_is_asked_when_there_is_one(office: Office) -> None:
    office.world.directory = MadeUpDirectory()
    office.remote.share(office.remote.add(None, "a.txt", b"1"), ANA, CLAIMS)
    source = office.connect()
    office.sync(source)
    found, _ = office.world.service.sharing.identities(source.id)
    assert {it.grantee.name: (it.is_there, it.suggestion) for it in found} == {
        "Claims Owners": (None, "owners-of-claims"),
        "Ana Novak": (True, None),
        "Claims handlers": (False, None),
    }


def test_a_match_that_makes_no_sense(office: Office) -> None:
    office.remote.share(office.remote.add(None, "a.txt", b"1"), ANA)
    source = office.connect()
    office.sync(source)
    sharing = office.world.service.sharing
    found, _ = sharing.identities(source.id)
    ana = next(it for it in found if it.grantee.kind is GranteeKind.PERSON)
    with pytest.raises(SharingError):
        sharing.match(ana.grantee.id, "Ana")
    with pytest.raises(IdentityNotFoundError):
        sharing.match("nobody", "ana@contoso.example")


def test_the_people_come_in_pages(office: Office) -> None:
    office.remote.share(office.remote.add(None, "a.txt", b"1"), ANA, CLAIMS)
    source = office.connect()
    office.sync(source)
    sharing = office.world.service.sharing
    names, cursor = [], None
    while True:
        some, cursor = sharing.identities(source.id, cursor=cursor, limit=1)
        names += [it.grantee.name for it in some]
        if cursor is None:
            break
    assert sorted(names) == ["Ana Novak", "Claims Owners", "Claims handlers"]


def test_nothing_of_it_stays_when_the_project_is_deleted(office: Office) -> None:
    office.remote.add(None, "a.txt", b"1")
    office.sync(office.connect())
    delete_project_data(office.world.ports, "project-1")
    with office.world.session() as session:
        assert session.query(AccessRow).count() == session.query(IdentityRow).count() == 0
