"""Who may see the pages of a made-up Confluence, in the cloud and on an own server. Every person
and group is made up, and nothing here ran against a real one."""

from __future__ import annotations

import httpx

from nx_engine.contracts.sources import AccessState, DocumentAccess
from nx_engine.modules.sources.tests.standin_confluence import SPACE, StandInCloud, StandInServer
from nx_engine.modules.sources.tests.test_confluence import HOME, Wiki, wiki

__all__ = ["wiki"]

ANA, CORA = ("user", "ana"), ("user", "cora")
CLAIMS, HR = ("group", "claims"), ("group", "hr")


def access(wiki: Wiki, path: str) -> DocumentAccess:
    id_ = wiki.document(path).id
    return wiki.world.service.get_access([id_])[id_]


def shown(wiki: Wiki, path: str) -> list[set[tuple[str, str]]]:
    """Every gate, from the space down to the page."""
    found = access(wiki, path)
    assert found.state is AccessState.KNOWN, found.note
    return [
        {(it.grantee.name, it.through or it.origin.value) for it in gate} for gate in found.gates
    ]


def test_a_person_has_to_pass_the_space_and_every_restriction(wiki: Wiki) -> None:
    remote = wiki.remote
    top = remote.add("Top")
    secret = remote.add("Secret", parent=top)
    plan = remote.add("Plan", parent=secret)
    remote.attach(plan, "numbers.txt", b"1, 2, 3")
    remote.entries[secret].only_for = [HR, ANA]
    remote.entries[plan].only_for = [ANA]
    remote.entries[top].only_edit = [ANA]
    wiki.sync(wiki.connect())

    space = {("claims-team", "place")}
    assert shown(wiki, f"{HOME}/Top.html") == [space]
    way = f"{HOME}/Top/Secret"
    assert shown(wiki, f"{way}.html") == [
        space,
        {("hr-team", "document"), ("Ana Novak", "document")},
    ]
    from_plan = [
        space,
        {("Ana Novak", "document")},
        {("hr-team", "Secret"), ("Ana Novak", "Secret")},
    ]
    assert shown(wiki, f"{way}/Plan.html") == from_plan
    assert shown(wiki, f"{way}/Plan/numbers.txt") == from_plan


def test_a_new_restriction_alone_is_found_and_reads_no_page(wiki: Wiki) -> None:
    top = wiki.remote.add("Top")
    wiki.remote.add("Below", parent=top)
    source = wiki.connect()
    wiki.sync(source)
    wiki.remote.calls.clear()
    wiki.remote.entries[top].only_for = [ANA]
    report = wiki.sync(source)
    assert (report.counts["access"], report.counts["narrowed"]) == (2, 2)
    asked = [str(call.url) for call in wiki.remote.calls]
    assert not [url for url in asked if "body" in url or "download" in url]
    [first, _], _ = wiki.world.service.sharing.narrowed("project-1")
    assert first.lost == ("claims-team",)


def test_somebody_who_left_stays_with_a_mark(wiki: Wiki) -> None:
    page = wiki.remote.add("Top")
    wiki.remote.entries[page].only_for = [ANA, CORA]
    wiki.sync(wiki.connect())
    [_, gate] = access(wiki, f"{HOME}/Top.html").gates
    assert {it.grantee.name: it.grantee.is_gone for it in gate} == {
        "Ana Novak": False,
        "Former user" if wiki.kind != "server" else "Unknown User": True,
    }


def test_a_space_that_does_not_say_who_may_see_it(wiki: Wiki) -> None:
    wiki.remote.add("Top")
    if isinstance(wiki.remote, StandInServer):
        wiki.remote.is_admin = False
    else:
        wiki.remote.space_for = {}
    wiki.sync(wiki.connect())
    found = access(wiki, f"{HOME}/Top.html")
    assert found.state is AccessState.UNKNOWN
    assert found.note is not None
    assert "administrator of the space" in found.note


def test_everybody_may_see_a_space() -> None:
    server = Wiki(kind="server", remote=StandInServer())
    server.remote.space_for = {SPACE: [("anonymous", "")]}
    server.remote.add("Top")
    server.sync(server.connect())
    assert shown(server, f"{HOME}/Top.html") == [{("Everybody, also without signing in", "place")}]


def test_a_cloud_with_roles_for_its_spaces() -> None:
    remote = StandInCloud()
    remote.with_roles = True
    remote.space_for = {SPACE: [("access_class", "all-licensed-users"), HR]}
    remote.add("Top")
    cloud = Wiki(kind="cloud", remote=remote)
    cloud.sync(cloud.connect())
    assert shown(cloud, f"{HOME}/Top.html") == [
        {("Everybody in the company", "place"), ("hr-team", "place")}
    ]


def test_a_folder_in_the_cloud_can_have_a_restriction() -> None:
    remote = StandInCloud()
    folder = remote.add("Folder", is_folder=True, only_for=[HR])
    remote.add("Inside", parent=folder)
    cloud = Wiki(kind="cloud", remote=remote)
    cloud.sync(cloud.connect())
    assert shown(cloud, f"{HOME}/Folder/Inside.html")[1] == {("hr-team", "Folder")}


def test_a_page_below_something_hidden_is_not_known(wiki: Wiki) -> None:
    hidden = wiki.remote.add("Hidden")
    wiki.remote.add("Below", parent=hidden)
    wiki.remote.entries[hidden].is_hidden = True
    wiki.sync(wiki.connect())
    [path] = wiki.paths()
    assert access(wiki, path).state is AccessState.UNKNOWN


def test_the_members_of_a_group_in_the_cloud() -> None:
    cloud = Wiki(kind="cloud", remote=StandInCloud())
    cloud.remote.add("Top")
    cloud.remote.space_for = {SPACE: [CLAIMS, HR]}
    cloud.sync(cloud.connect())
    [gate] = access(cloud, f"{HOME}/Top.html").gates
    assert {it.grantee.name: it.grantee.members for it in gate} == {
        "claims-team": ("ana@company.example",),
        "hr-team": (),  # Its only member shows no address.
    }


def test_a_token_without_the_scopes_for_names_still_tells_the_ids() -> None:
    remote = StandInCloud()
    page = remote.add("Top")
    remote.entries[page].only_for = [ANA, HR]
    cloud = Wiki(kind="cloud", remote=remote)
    answer = remote.answer

    def refuses_names(request: httpx.Request) -> httpx.Response:
        if "/rest/api/group" in request.url.path or "/rest/api/user" in request.url.path:
            text = "Unauthorized; scope does not match"
            return httpx.Response(401, json={"code": 401, "message": text})
        return answer(request)

    remote.answer = refuses_names  # type: ignore[method-assign]
    report = cloud.sync(cloud.connect())
    assert report.state == "finished"
    assert shown(cloud, f"{HOME}/Top.html") == [
        {("Group claims", "place")},
        {("Atlassian account ana", "document"), ("Group hr", "document")},
    ]


def test_a_long_list_of_people_on_a_server_is_read_to_its_end() -> None:
    remote = StandInServer()
    page = remote.add("Top")
    remote.people |= {f"person-{number}": f"Person {number}" for number in range(450)}
    remote.entries[page].only_for = [("user", f"person-{number}") for number in range(450)]
    server = Wiki(kind="server", remote=remote)
    server.sync(server.connect())
    assert len(shown(server, f"{HOME}/Top.html")[1]) == 450
