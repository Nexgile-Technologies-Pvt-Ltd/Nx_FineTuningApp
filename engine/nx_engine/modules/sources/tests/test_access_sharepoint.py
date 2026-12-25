"""Who may see the files of a library, against a made-up SharePoint with each kind of permission.
Every person, group and address is made up, and nothing here ran against a real company.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from nx_engine.contracts.sources import (
    AccessState,
    DocumentAccess,
    GranteeKind,
    GrantOrigin,
)
from nx_engine.modules.sources.connect import CLIENT_SECRET
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_sharepoint import (
    OWNERS,
    SECRET,
    StandInSharePoint,
    Trouble,
    for_group,
    for_person,
    permission,
)
from nx_engine.modules.sources.tests.test_sharepoint import SETTINGS

ANA = for_person("ana", "Ana Novak", "Ana.Novak@contoso.example")
CLAIMS = for_group("group-claims", "Claims handlers")
HR = for_group("group-hr", "HR", "write")
EVERYBODY = permission(
    "made-up-everybody",
    grantedToV2={
        "siteUser": {
            "id": "4",
            "displayName": "Everyone except external users",
            "loginName": "c:0-.f|rolemanager|spo-grid-all-users/made-up-tenant",
        }
    },
)
TEAM = permission(
    "made-up-team",
    "write",
    grantedToV2={
        "siteUser": {
            "id": "9",
            "displayName": "Claims Members",
            "loginName": "c:0o.c|federateddirectoryclaimprovider|group-team",
        }
    },
)
A_PROGRAM = permission(
    "made-up-app", grantedToV2={"application": {"id": "app", "displayName": "X"}}
)
LINK_FOR_ALL = permission("link-1", link={"scope": "anonymous", "type": "view"})
LINK_FOR_THE_COMPANY = permission("link-2", link={"scope": "organization", "type": "view"})
LINK_FOR_ONE = permission(
    "link-3",
    link={"scope": "users", "type": "view"},
    grantedToIdentitiesV2=[
        {"user": {"id": "ben", "displayName": "Ben Ito", "email": "ben@contoso.example"}}
    ],
)
AN_OLD_LINK = permission(
    "link-4",
    link={"scope": "anonymous", "type": "view"},
    expirationDateTime="2026-01-01T00:00:00Z",
)
NO_NEW_ACCESS = permission("link-5", link={"scope": "existingAccess", "type": "view"})
INVITED = permission("invited", invitation={"email": "Guest@partner.example"})
LIMITED = permission("limited", "sp.limited access", grantedToV2=HR["grantedToV2"])

type Shown = set[tuple[str, str]]


@dataclass
class Office(Company):
    remote: StandInSharePoint = field(default_factory=StandInSharePoint)

    def connect(self, **settings: Any) -> SourceRow:
        return self.connect_to(
            self.remote.answer, "sharepoint", {**SETTINGS, **settings}, {CLIENT_SECRET: SECRET}
        )

    def access(self, path: str) -> DocumentAccess:
        id_ = self.document(path).id
        return self.world.service.get_access([id_])[id_]

    def shown(self, path: str) -> Shown:
        """The names of who has access, each with where it comes from."""
        found = self.access(path)
        assert found.state is AccessState.KNOWN, found.note
        [gate] = found.gates
        return {(it.grantee.name, it.through or it.origin.value) for it in gate}


@pytest.fixture
def office(monkeypatch: pytest.MonkeyPatch) -> Iterator[Office]:
    office = Office()
    note_waits(office, monkeypatch)
    yield office


@pytest.fixture(params=[True, False], ids=["all at once", "one by one"])
def test_site(office: Office, request: pytest.FixtureRequest) -> Office:
    """One file or more for each kind of permission."""
    remote = office.remote
    remote.expands = request.param
    remote.items[remote.root].permissions = [OWNERS, CLAIMS, A_PROGRAM]
    remote.groups["group-claims"] = [
        ("ana", "Ana Novak", "Ana.Novak@contoso.example"),
        ("cora", "Cora Diaz", "cora@contoso.example"),
    ]
    remote.add(None, "inherited.txt", b"1")
    remote.share(remote.add(None, "one person.txt", b"2"), ANA)
    remote.share(remote.add(None, "everybody.txt", b"3"), EVERYBODY, A_PROGRAM)
    remote.share(remote.add(None, "links.txt", b"4"), LINK_FOR_THE_COMPANY, LINK_FOR_ONE)
    remote.share(remote.add(None, "public.txt", b"5"), LINK_FOR_ALL, NO_NEW_ACCESS)
    remote.share(remote.add(None, "no more.txt", b"6"), AN_OLD_LINK, LIMITED, INVITED)
    people = remote.add(None, "People")
    remote.share(people, HR)
    remote.add(people, "salaries.txt", b"7")
    deeper = remote.add(people, "2026")
    remote.add(deeper, "plan.txt", b"8")
    remote.share(remote.add(deeper, "shared.txt", b"9"), HR, TEAM)
    return office


def test_the_access_of_every_document_matches_the_test_site(test_site: Office) -> None:
    test_site.sync(test_site.connect())
    owners, here = "Claims Owners", GrantOrigin.PLACE.value
    # The owners have access to all of it. They are set for each file again when it has
    # permissions of its own, and SharePoint does not tell the difference.
    expected: dict[str, Shown] = {
        "inherited.txt": {(owners, here), ("Claims handlers", here)},
        "one person.txt": {(owners, here), ("Ana Novak", "document")},
        "everybody.txt": {(owners, here), ("Everybody in the company", "document")},
        "links.txt": {
            (owners, here),
            ("Everybody in the company", "link"),
            ("Ben Ito", "document"),
        },
        "public.txt": {(owners, here), ("Everybody, also without signing in", "link")},
        "no more.txt": {(owners, here), ("Guest@partner.example", "document")},
        "People/salaries.txt": {(owners, here), ("HR", "People")},
        "People/2026/plan.txt": {(owners, here), ("HR", "People")},
        "People/2026/shared.txt": {
            (owners, here),
            ("HR", "People"),
            ("Claims Members", "document"),
        },
    }
    assert {path: test_site.shown(path) for path in test_site.paths()} == expected


def test_a_group_brings_its_members_also_through_other_groups(test_site: Office) -> None:
    """Microsoft answers for nested groups as well, as ``transitiveMembers``."""
    test_site.sync(test_site.connect())
    [gate] = test_site.access("inherited.txt").gates
    people = {it.grantee.name: it.grantee for it in gate}
    handlers = people["Claims handlers"]
    assert handlers.kind is GranteeKind.GROUP
    assert handlers.login == "group-claims"
    assert handlers.members == ("ana.novak@contoso.example", "cora@contoso.example")
    # A group of the site itself. Microsoft Graph does not say who is in it.
    assert (people["Claims Owners"].login, people["Claims Owners"].members) == (None, None)


def test_a_person_is_known_by_the_address_of_the_sign_in(test_site: Office) -> None:
    test_site.sync(test_site.connect())
    [gate] = test_site.access("one person.txt").gates
    ana = next(it.grantee for it in gate if it.grantee.kind is GranteeKind.PERSON)
    assert ana.login == "ana.novak@contoso.example"


def test_a_change_of_permission_alone_reads_no_content(office: Office) -> None:
    remote = office.remote
    folder = remote.add(None, "Reports")
    remote.share(folder, CLAIMS, HR)
    remote.add(folder, "a.txt", b"1")
    remote.add(folder, "b.txt", b"2")
    source = office.connect()
    office.sync(source)
    before = office.document("Reports/a.txt")
    office.world.events.published.clear()
    remote.calls.clear()

    remote.share(folder, CLAIMS)
    report = office.sync(source)

    assert not [call for call in remote.calls if "content" in call or "download" in call]
    assert (report.counts["access"], report.counts["narrowed"]) == (2, 2)
    assert not report.counts.get("changed")
    after = office.document("Reports/a.txt")
    assert (after.version, after.digest, after.state) == (
        before.version,
        before.digest,
        before.state,
    )
    assert {name for name, _ in office.shown("Reports/a.txt")} == {
        "Claims Owners",
        "Claims handlers",
    }
    told = [data for topic, data in office.world.events.published if "kind" in data]
    assert {(data["kind"], data["narrowed"]) for data in told} == {("audience_changed", True)}
    assert len(told) == 2
    [first, _], _ = office.world.service.sharing.narrowed("project-1")
    assert (first.lost, first.path) == (("HR",), "Reports/a.txt")

    remote.share(folder, CLAIMS, HR)
    office.sync(source)
    assert office.access("Reports/a.txt").narrowed_at is None, "everybody has it again"


def test_a_new_file_is_not_a_change_of_permissions(office: Office) -> None:
    office.remote.add(None, "a.txt", b"1")
    source = office.connect()
    report = office.sync(source)
    assert not report.counts.get("access")
    assert office.world.events.kinds() == ["added"]


def test_a_deleted_person_or_group_stays_with_a_mark(office: Office) -> None:
    remote = office.remote
    remote.share(remote.add(None, "a.txt", b"1"), ANA, HR)
    remote.groups["group-hr"] = [("ana", "Ana Novak", "ana.novak@contoso.example")]
    source = office.connect()
    office.sync(source)

    remote.deleted_people.add("ana")
    remote.groups["group-hr"] = None
    report = office.sync(source)

    [gate] = office.access("a.txt").gates
    assert {it.grantee.name: it.grantee.is_gone for it in gate} == {
        "Claims Owners": False,
        "Ana Novak": True,
        "HR": True,
    }
    assert not report.counts.get("access"), "nobody lost anything"

    remote.share(next(i for i, it in remote.items.items() if it.name == "a.txt"))
    office.sync(source)
    assert office.access("a.txt").narrowed_at is None, "only deleted accounts were taken out"


def test_the_app_may_not_look_into_the_groups(office: Office) -> None:
    office.remote.may_ask_entra = False
    office.remote.share(office.remote.add(None, "a.txt", b"1"), CLAIMS)
    report = office.sync(office.connect())
    assert report.state == "finished"
    [gate] = office.access("a.txt").gates
    assert {it.grantee.name: it.grantee.members for it in gate} == {
        "Claims Owners": None,
        "Claims handlers": None,
    }


def test_a_short_list_for_somebody_who_is_no_owner_counts_as_not_known(office: Office) -> None:
    """Microsoft: a caller that is not an owner gets only the permissions that apply to it."""
    remote = office.remote
    remote.items[remote.root].permissions = [A_PROGRAM, CLAIMS]
    remote.add(None, "a.txt", b"1")
    office.sync(office.connect())
    found = office.access("a.txt")
    assert (found.state, found.gates) == (AccessState.UNKNOWN, ())
    assert found.note is not None
    assert "owner" in found.note


def test_sharepoint_refuses_to_say_it(office: Office) -> None:
    remote = office.remote
    remote.add(None, "a.txt", b"1")
    remote.expands = False
    remote.troubles.append(Trouble("/permissions", 403, times=9, code="accessDenied"))
    report = office.sync(office.connect())
    assert (report.state, report.counts["added"]) == ("finished", 1)
    assert office.access("a.txt").state is AccessState.UNKNOWN


def test_what_was_known_stays_when_sharepoint_is_broken(office: Office) -> None:
    remote = office.remote
    remote.share(remote.add(None, "a.txt", b"1"), CLAIMS)
    remote.expands = False
    source = office.connect()
    office.sync(source)
    before = office.access("a.txt")

    remote.troubles.append(Trouble("/permissions", 500, times=99))
    report = office.sync(source)

    assert report.state == "finished"
    assert office.access("a.txt") == before
    overview = office.world.service.sharing.overview(source.id)
    assert overview.problem is not None
    assert "500" in overview.problem["message"]
    remote.troubles.clear()
    office.sync(source)
    assert office.world.service.sharing.overview(source.id).problem is None


def test_only_folders_with_documents_are_opened(office: Office) -> None:
    remote = office.remote
    inside = remote.add(None, "Final")
    remote.add(inside, "a.txt", b"1")
    outside = remote.add(None, "Drafts")
    source = office.connect()
    office.sync(source)
    assert not [call for call in remote.calls if f"{outside}/children" in call]


def test_a_chosen_folder_knows_what_was_set_above_it(office: Office) -> None:
    remote = office.remote
    folder = remote.add(None, "Final")
    remote.share(folder, CLAIMS)
    remote.add(folder, "a.txt", b"1")
    office.sync(office.connect(folder=folder))
    assert office.shown("a.txt") == {("Claims Owners", "place"), ("Claims handlers", "place")}
