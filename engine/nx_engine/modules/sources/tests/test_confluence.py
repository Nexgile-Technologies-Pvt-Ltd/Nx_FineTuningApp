"""Confluence in the cloud and on an own server, against made-up ones. Nothing here ran against a
real one."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.connect import TOKEN, SettingsError, addresses
from nx_engine.modules.sources.connectors.base import ConnectionProblemError, StoppedError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests import standin_confluence as standin
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.samples import pdf
from nx_engine.modules.sources.tests.standin_confluence import (
    SPACE,
    StandInCloud,
    StandInConfluence,
    StandInServer,
)

HOME = "Claims handling"


@dataclass
class Wiki(Company):
    kind: str = "cloud"
    remote: StandInConfluence = field(kw_only=True)

    @property
    def settings(self) -> dict[str, Any]:
        if self.kind == "server":
            return {"at": "inside", "address": f"https://{standin.SERVER}/confluence"}
        return {
            "address": f"https://{standin.SITE}/wiki/home",
            "email": standin.EMAIL,
            "token_has_scopes": self.kind == "cloud",
        }

    def connect(self, *, token: str = standin.TOKEN, **settings: Any) -> SourceRow:
        return self.connect_to(
            self.remote.answer,
            "confluence",
            {**self.settings, "space": SPACE, **settings},
            {TOKEN: token},
        )

    def content(self, path: str) -> str:
        return self.world.artifacts.files[self.document(path).digest].decode()

    def problem(self, source: SourceRow) -> ConnectionProblemError:
        with pytest.raises(ConnectionProblemError) as found:
            self.world.service.check_source(source.id)
        return found.value


def new_remote(kind: str) -> StandInConfluence:
    return StandInServer() if kind == "server" else StandInCloud(with_scopes=kind == "cloud")


@pytest.fixture(params=["cloud", "cloud_site", "server"])
def wiki(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Wiki]:
    wiki = Wiki(kind=request.param, remote=new_remote(request.param))
    note_waits(wiki, monkeypatch)
    yield wiki
    wiki.world.service.connections.close()


def test_pages_come_with_their_place_and_their_attachments(wiki: Wiki) -> None:
    home = wiki.remote.add("Home", "<p>Welcome, made up.</p>")
    rules = wiki.remote.add("Rules 1/2026", "<p>Made-up rules &amp; “more”.</p>", parent=home)
    wiki.remote.attach(rules, "Größe & Maß #1.txt", b"Made-up attachment.")
    wiki.remote.add("Secret", is_hidden=True)
    wiki.remote.add("Other space", space="HR")
    source = wiki.connect()
    report = wiki.sync(source)
    assert wiki.paths() == [
        f"{HOME}/Home.html",
        f"{HOME}/Home/Rules 1_2026.html",
        f"{HOME}/Home/Rules 1_2026/Größe & Maß #1.txt",
    ]
    assert report.counts["added"] == 3
    page = wiki.content(f"{HOME}/Home/Rules 1_2026.html")
    assert "<h1>Rules 1_2026</h1>" in page and "Made-up rules &amp; “more”." in page
    assert wiki.content(f"{HOME}/Home/Rules 1_2026/Größe & Maß #1.txt") == "Made-up attachment."


def test_the_next_sync_reads_only_what_changed(wiki: Wiki) -> None:
    first = wiki.remote.add("First")
    second = wiki.remote.add("Second")
    third = wiki.remote.add("Third")
    wiki.remote.attach(first, "a.txt", b"one")
    wiki.remote.attach(first, "b.txt", b"two")
    source = wiki.connect()
    wiki.sync(source)
    wiki.remote.calls.clear()
    wiki.remote.write(second, "<p>Another text.</p>")
    wiki.remote.attach(first, "a.txt", b"one, second version")
    wiki.remote.entries[third].is_there = False
    report = wiki.sync(source)
    assert (report.counts["changed"], report.counts["deleted"]) == (2, 1)
    assert wiki.document(f"{HOME}/Third.html").state is DocumentState.DELETED
    assert wiki.content(f"{HOME}/First/a.txt") == "one, second version"
    urls = [str(call.url) for call in wiki.remote.calls]
    assert sum(second in url and "body" in url for url in urls) == (
        1 if wiki.kind == "server" else 2
    )
    assert not any(first in url and "body" in url for url in urls), "the first page is as before"


def test_a_page_that_moves_to_another_space_keeps_its_history(wiki: Wiki) -> None:
    page = wiki.remote.add("Rules")
    wiki.remote.attach(page, "a.txt", b"made up")
    wiki.remote.add("Home", space="HR")
    source = wiki.connect(space="*")
    wiki.sync(source)
    before = wiki.document(f"{HOME}/Rules.html")
    wiki.remote.entries[page].space = "HR"
    wiki.remote.write(page, "<p>Now for the people team.</p>")
    wiki.sync(source)
    after = wiki.document("People/Rules.html")
    assert (after.id, after.version) == (before.id, 2)
    assert wiki.document("People/Rules/a.txt").version == 1


def test_a_page_that_leaves_the_connected_space_is_kept_as_deleted(wiki: Wiki) -> None:
    page = wiki.remote.add("Rules")
    for number in range(3):
        wiki.remote.add(f"Page {number}")
    source = wiki.connect()
    wiki.sync(source)
    before = wiki.document(f"{HOME}/Rules.html").id
    wiki.remote.entries[page].space = "HR"
    wiki.sync(source)
    gone = wiki.document(f"{HOME}/Rules.html")
    assert (gone.id, gone.state) == (before, DocumentState.DELETED)
    wiki.remote.entries[page].space = SPACE
    wiki.sync(source)
    back = wiki.document(f"{HOME}/Rules.html")
    assert (back.id, back.version) == (before, 1)


def test_all_spaces_without_those_of_single_persons(wiki: Wiki) -> None:
    wiki.remote.add("Rules")
    wiki.remote.add("Holidays", space="HR")
    wiki.remote.add("My notes", space="~sample")
    wiki.sync(wiki.connect(space="*"))
    assert wiki.paths() == [f"{HOME}/Rules.html", "People/Holidays.html"]


def test_included_text_is_read_and_other_macros_are_marked(wiki: Wiki) -> None:
    wiki.remote.add(
        "Rules",
        "<p>Text of the page.</p><div>Text from the included page.</div>"
        '<div class="panel error">Unable to render</div>',
        stored='<ac:structured-macro ac:name="include"><ri:page ri:content-title="Other"/>'
        '</ac:structured-macro><ac:structured-macro ac:schema-version="1" ac:name="drawio"/>'
        '<ac:structured-macro ac:name="info"/>',
    )
    wiki.remote.add("Plain", '<p class="terror">Only text.</p>')
    wiki.sync(wiki.connect())
    page = wiki.content(f"{HOME}/Rules.html")
    assert "Text from the included page." in page
    assert 'content="drawio"' in page and "Confluence could not show it" in page
    assert 'content="include"' not in page
    assert "nx-not-read" not in wiki.content(f"{HOME}/Plain.html")


def test_a_page_without_text_is_skipped(wiki: Wiki) -> None:
    wiki.remote.add("Nothing", "")
    wiki.remote.add("Rules")
    assert wiki.sync(wiki.connect()).counts["added"] == 1
    assert wiki.document(f"{HOME}/Nothing.html").state_reason == "The file is empty."


def test_a_page_that_changes_after_the_list_is_read_as_it_is_now(wiki: Wiki) -> None:
    page = wiki.remote.add("Rules")
    source = wiki.connect()
    asked: list[bool] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if "export_view" in str(request.url) and not asked:
            asked.append(True)
            wiki.remote.write(page, "<p>Changed meanwhile.</p>")
        return wiki.remote.answer(request)

    wiki.world.security.egress.respond = answer
    wiki.sync(source)
    assert "Changed meanwhile." in wiki.content(f"{HOME}/Rules.html")
    assert wiki.sync(source).counts["unchanged"] == 1


def test_a_page_that_is_gone_after_the_list_is_noted(wiki: Wiki) -> None:
    page = wiki.remote.add("Rules")
    wiki.remote.add("Other")
    source = wiki.connect()

    def answer(request: httpx.Request) -> httpx.Response:
        if "export_view" in str(request.url):
            wiki.remote.entries[page].is_there = False
        return wiki.remote.answer(request)

    wiki.world.security.egress.respond = answer
    assert wiki.sync(source).counts["added"] == 1
    assert "deleted between" in wiki.document(f"{HOME}/Rules.html").state_reason


@pytest.mark.parametrize("size", [1, 2])
def test_the_lists_come_in_pages(wiki: Wiki, size: int) -> None:
    wiki.remote.page_size = size
    for number in range(5):
        page = wiki.remote.add(f"Page {number}")
        wiki.remote.attach(page, "a.txt", f"made up {number}".encode())
    assert wiki.sync(wiki.connect()).counts["added"] == 10


def test_a_list_that_never_ends_deletes_nothing(wiki: Wiki) -> None:
    wiki.remote.add("Rules")
    source = wiki.connect()
    wiki.sync(source)

    def answer(request: httpx.Request) -> httpx.Response:
        found = wiki.remote.answer(request)
        if request.url.path.endswith(("/pages", "/content/scan")):
            return httpx.Response(200, json={"results": [], "_links": {"next": "/x?cursor=1"}})
        return found

    wiki.world.security.egress.respond = answer
    report = wiki.sync(source)
    assert report.state == SyncState.FAILED
    assert "ended the list too early" in str(report.error)
    assert wiki.document(f"{HOME}/Rules.html").state is not DocumentState.DELETED


def test_the_spaces_to_choose_from(wiki: Wiki) -> None:
    source = wiki.connect(space="")
    assert "No space is chosen" in wiki.problem(source).detail
    places = wiki.world.service.list_places(source.id)
    assert [place.name for place in places] == [
        "All spaces, without the personal ones",
        "Claims handling (CLAIMS)",
        "People (HR)",
        "Sample Person (~sample)",
    ]
    assert [place.settings for place in places[:2]] == [{"space": "*"}, {"space": SPACE}]
    assert wiki.world.service.list_places(source.id, places[1].id) == []


def test_a_space_that_is_not_there_is_named(wiki: Wiki) -> None:
    problem = wiki.problem(wiki.connect(space="NOTHING"))
    assert "no space “NOTHING”" in problem.detail
    assert "“View”" in problem.next_step


def test_a_token_that_is_over_is_explained(wiki: Wiki) -> None:
    problem = wiki.problem(wiki.connect(token="another"))
    assert "does not accept this token" in problem.detail
    wanted = "Personal access tokens" if wiki.kind == "server" else "scopes"
    assert wanted in problem.next_step
    assert "another" not in problem.next_step


def test_the_token_goes_only_to_atlassian_or_the_own_server(wiki: Wiki) -> None:
    wiki.remote.attach(wiki.remote.add("Rules"), "a.txt", b"made up")
    source = wiki.connect()
    wiki.sync(source)
    with_token = {call.url.host for call in wiki.remote.calls if "Authorization" in call.headers}
    hosts = {"cloud": standin.GATEWAY, "cloud_site": standin.SITE, "server": standin.SERVER}
    assert with_token == {hosts[wiki.kind]}
    named = {address.host for address in addresses("confluence", source.settings)}
    assert {call.url.host for call in wiki.remote.calls} <= named


# Only in the cloud


def cloud_of(monkeypatch: pytest.MonkeyPatch) -> tuple[Wiki, StandInCloud]:
    remote = StandInCloud()
    wiki = Wiki(kind="cloud", remote=remote)
    note_waits(wiki, monkeypatch)
    return wiki, remote


def test_folders_of_the_cloud_are_a_part_of_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    wiki, remote = cloud_of(monkeypatch)
    top = remote.add("Home")
    folder = remote.add("Archive 2025", is_folder=True, parent=top)
    inner = remote.add("Quarter 1", is_folder=True, parent=folder)
    remote.add("Old rules", parent=inner)
    remote.add("Older rules", parent=inner)
    hidden = remote.add("Board", is_folder=True, is_hidden=True, parent=top)
    remote.add("Below a hidden one", parent=hidden)
    wiki.sync(wiki.connect())
    assert wiki.paths() == [
        f"{HOME}/Below a hidden one.html",
        f"{HOME}/Home.html",
        f"{HOME}/Home/Archive 2025/Quarter 1/Old rules.html",
        f"{HOME}/Home/Archive 2025/Quarter 1/Older rules.html",
    ]
    asked = [call.url.path.partition("/folders/")[2] for call in remote.calls]
    once_for_the_list_and_once_for_the_people = 2
    assert Counter(it for it in asked if it.isdigit()) == dict.fromkeys(
        (folder, inner, hidden), once_for_the_list_and_once_for_the_people
    )


def test_a_small_space_in_a_large_site_is_asked_page_by_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wiki, remote = cloud_of(monkeypatch)
    remote.page_size = 2
    remote.attach(remote.add("Rules"), "a.txt", b"made up")
    for number in range(20):
        remote.attach(remote.add(f"Page {number}", space="HR"), "b.txt", b"made up")
    source = wiki.connect()
    remote.calls.clear()
    assert wiki.sync(source).counts["added"] == 2
    lists = [call for call in remote.calls if call.url.path.endswith("/v2/attachments")]
    assert len(lists) == 2, "one for each page of the space, and a look whether there is more"


def test_a_missing_scope_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    wiki, remote = cloud_of(monkeypatch)
    remote.add("Rules")
    remote.missing_scope = "attachments"
    problem = wiki.problem(wiki.connect())
    assert "does not have all the rights" in problem.detail
    assert "read:attachment:confluence" in problem.next_step


def test_content_from_an_address_that_nobody_allowed_is_not_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wiki, remote = cloud_of(monkeypatch)
    remote.attach(remote.add("Rules"), "a.txt", b"made up")
    source = wiki.connect()

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/download"):
            target = "https://media.somewhere-else.example/file"
            return httpx.Response(302, headers={"Location": target})
        assert request.url.host != "media.somewhere-else.example"
        return remote.answer(request)

    wiki.world.security.egress.respond = answer
    report = wiki.sync(source)
    assert report.state == SyncState.FAILED
    assert "media.somewhere-else.example" in f"{report.error} {report.error_next_step}"


# Only on an own server


def server_of(monkeypatch: pytest.MonkeyPatch) -> tuple[Wiki, StandInServer]:
    remote = StandInServer()
    wiki = Wiki(kind="server", remote=remote)
    note_waits(wiki, monkeypatch)
    return wiki, remote


@pytest.mark.parametrize("brings", [0, 2, 25])
def test_attachments_that_do_not_come_along_are_asked_for(
    monkeypatch: pytest.MonkeyPatch, brings: int
) -> None:
    wiki, remote = server_of(monkeypatch)
    remote.brings_attachments = brings
    many, few = remote.add("Many"), remote.add("Few")
    for number in range(3):
        remote.attach(many, f"{number}.txt", f"made up {number}".encode())
    remote.attach(few, "x.txt", b"made up x")
    assert wiki.sync(wiki.connect()).counts["added"] == 6
    asked = [call for call in remote.calls if call.url.path.endswith("/child/attachment")]
    assert len(asked) == {0: 2, 2: 1, 25: 0}[brings]


def test_a_download_that_leads_to_the_sign_in_is_no_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wiki, remote = server_of(monkeypatch)
    remote.attach(remote.add("Rules"), "a.txt", b"made up")
    source = wiki.connect()

    def answer(request: httpx.Request) -> httpx.Response:
        if "/download/" in request.url.path:
            target = f"https://{standin.SERVER}/confluence/login.action"
            return httpx.Response(302, headers={"Location": target})
        return remote.answer(request)

    wiki.world.security.egress.respond = answer
    assert wiki.sync(source).counts["added"] == 1
    assert "not allowed" in wiki.document(f"{HOME}/Rules/a.txt").state_reason


@pytest.mark.parametrize(
    ("answer", "wanted"),
    [
        (httpx.Response(404, text="nothing"), "needs Confluence 7.18 or newer"),
        (
            httpx.Response(301, headers={"Location": "https://new-wiki.company.example/x"}),
            "It leads to https://new-wiki.company.example.",
        ),
        (httpx.Response(302, headers={"Location": "/login.action"}), "does not accept this token"),
    ],
)
def test_an_address_that_does_not_fit_is_explained(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response, wanted: str
) -> None:
    wiki, remote = server_of(monkeypatch)
    source = wiki.connect()
    remote.troubles.append(answer)
    assert wanted in wiki.problem(source).detail


@pytest.mark.parametrize(
    "settings",
    [
        {"at": "cloud", "address": "https://wiki.company.example", "email": "a@b.example"},
        {"at": "inside", "address": "https://sample.atlassian.net"},
        {"at": "cloud", "address": "http://sample.atlassian.net", "email": "a@b.example"},
        {"at": "cloud", "address": "https://sample.atlassian.net"},
        {"at": "inside", "address": "https://name:word@wiki.company.example"},
    ],
)
def test_settings_that_do_not_fit_are_refused(settings: dict[str, Any]) -> None:
    with pytest.raises(SettingsError):
        addresses("confluence", settings)


def test_stopping_works_while_the_list_comes(monkeypatch: pytest.MonkeyPatch) -> None:
    wiki, remote = server_of(monkeypatch)
    remote.add("Rules")
    source = wiki.connect()
    connector = wiki.world.service.connections.open(source, should_stop=lambda: True)
    with pytest.raises(StoppedError):
        list(connector.list_items())
    connector.close()


def test_a_pdf_attachment_is_a_document_of_its_own(wiki: Wiki) -> None:
    wiki.remote.attach(wiki.remote.add("Rules"), "Policy.pdf", pdf(["Made-up policy."]))
    wiki.sync(wiki.connect())
    assert wiki.document(f"{HOME}/Rules/Policy.pdf").digest is not None
