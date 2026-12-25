"""Who may do what on the team server: every route with every role (#191, ADM-2)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send

from nx_engine.contracts.security import AuditFilter, OwnWorkError, Right
from nx_engine.core import jobs
from nx_engine.core.api import create_app
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.modules.security.audit.reads import SHOWS_TEXTS
from nx_engine.modules.security.identity import places, roles_page, service_accounts, who
from nx_engine.modules.security.identity.gate import OPEN_PAGES
from nx_engine.modules.security.identity.rights import (
    API,
    DESKTOP_ONLY,
    EVERYONE,
    EVERYWHERE,
    NOWHERE,
    Need,
    Reach,
    Routes,
    need_from,
    needs,
    reach_of,
    written_down,
)
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, Grant, Role
from nx_engine.modules.security.identity.scim.messages import ERROR
from nx_engine.modules.security.service import for_workspace
from nx_engine.modules.security.tests import slow_job as slow_job
from nx_engine.modules.security.tests.team_server import (
    CLAIMS,
    PAYMENTS,
    TeamServer,
    as_server,
    id_of,
    running,
)

type Paths = Mapping[str, Mapping[str, Any]]

# The roles of docs/requirements.md, written down a second time on purpose: whoever changes who may
# do what has to say so in two places.
MAY: Mapping[Role, set[str]] = {
    Role.ADMIN: {"look", "manage"},
    Role.BUILDER: {"look", "read_content", "review", "build"},
    Role.APPROVER: {"look", "read_content", "review", "set_rules", "read_blind_test", "approve"},
    Role.VIEWER: {"look", "review"},
}
ID = "01900000-0000-7000-8000-00000000000a"


def with_all_modules(settings: Settings) -> Settings:
    names = frozenset(module.name for module in all_modules())
    return replace(settings, enable_modules=names, disable_modules=frozenset())


@pytest.fixture(scope="module")
def paths(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """Every route of every module, also of those that are still hidden."""
    settings = Settings(data_dir=tmp_path_factory.mktemp("data"))
    found: Paths = create_app(with_all_modules(settings)).openapi()["paths"]
    return found


def filled(path: str) -> str:
    return re.sub(r"\{[^}]+\}", ID, path)


# -- the table --------------------------------------------------------------------------------- #


def test_each_route_says_who_may_call_it(paths: Paths) -> None:
    silent = [f"{method} {path}" for method, path, need in needs(paths, written_down()) if not need]
    assert not silent, (
        "\nThese routes do not say who may call them on the team server, or name no right. Add "
        'openapi_extra={"x-right": "look"} next to "x-audit", or another right from '
        "docs/roles.md:\n" + "\n".join(silent)
    )


def test_a_new_route_without_a_right_is_found() -> None:
    def need(route: dict[str, Any]) -> Need | None:
        return next(needs({f"{API}x/things": {"post": route}}, {}))[2]

    assert need({}) is None
    assert need({"x-right": "bild"}) is None
    assert need({"x-right": "build in some projects"}) is None
    assert need({"x-right": ["build"]}) is None
    assert need({"x-right": "build"}) == Need(Right.BUILD)
    assert need({"x-right": "build everywhere"}) == Need(Right.BUILD, everywhere=True)
    assert need({"x-right": "everyone"}) == EVERYONE
    assert need({"x-right": "desktop_only"}) == DESKTOP_ONLY


def test_what_a_route_says_itself_counts_more_than_the_table() -> None:
    table = {f"GET {API}x/things": "look"}
    path = {f"{API}x/things": {"get": {"x-right": "manage"}}}
    assert next(needs(path, table))[2] == Need(Right.MANAGE)


def test_each_request_means_one_route(paths: Paths) -> None:
    """Where two routes fit, such as `/alerts/{id}` and `/alerts/not-shown`, both have to agree."""
    routes = Routes(paths)
    for method, path, need in needs(paths, written_down()):
        meant = routes.matching(method, filled(path))
        assert (path, need) in meant
        assert {it for _, it in meant} == {need}, f"{method} {path}: {meant}"


# -- every route with every role --------------------------------------------------------------- #


class Answers:
    """Stands behind the gate instead of the routes, and says in which projects it let one in."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        reach = who.reach()
        shown = "every" if reach.everywhere else ",".join(sorted(reach.projects)) or "none"
        headers = [(b"x-reach", shown.encode())]
        await send({"type": "http.response.start", "status": 204, "headers": headers})
        await send({"type": "http.response.body", "body": b""})


@pytest.fixture
def behind_the_gate(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    app = as_server(with_all_modules(settings), monkeypatch)
    app.user_middleware.append(Middleware(Answers))
    with running(app, monkeypatch) as server:
        yield server


def test_every_route_with_every_role(behind_the_gate: TeamServer, paths: Paths) -> None:
    server = behind_the_gate
    for role in Role:
        server.add(role.value, (role, CLAIMS))
        server.everywhere(f"{role.value}-of-all", role)
    tried = 0
    for method, path, need in needs(paths, written_down()):
        assert need is not None
        if path.startswith(f"{API}security/sign-in") or path == f"{API}core/health":
            continue  # these are open before anybody has signed in
        if path in OPEN_PAGES:
            assert server.ask("nobody", method, path).headers["x-reach"] == "none"
            continue
        for role in Role:
            may = need.right is None or need.right.value in MAY[role]
            for name, reach in ((role.value, CLAIMS), (f"{role.value}-of-all", "every")):
                answer = server.ask(name, method, filled(path))
                tried += 1
                if need.desktop_only:
                    wanted: object = (403, "security.desktop_only_not_allowed")
                elif need.login_service:
                    assert answer.json()["schemas"] == [ERROR]
                    assert answer.status_code == 403, f"{name}: {method} {path}"
                    continue
                elif not may or (need.everywhere and reach != "every"):
                    wanted = (403, "security.right_required")
                else:
                    wanted = (204, reach)
                got = answer.headers.get("x-reach") or answer.json()["code"]
                assert (answer.status_code, got) == wanted, f"{name}: {method} {path}"
    assert tried > 3000


# -- a program approves nothing (#192, ADM-3) ------------------------------------------------------ #

DECIDES = re.compile(r"accept|allow|approv|confirm|decid|decision|dismiss|kept|release|waive")
NO_DECISIONS = {
    f"POST {API}catalogue/updates/items/{{item_id}}/check": "the app itself looks at the model again",
    f"POST {API}curation/duplicates/groups/{{group_id}}/keep-all": "which copy stays in the data",
    f"POST {API}curation/duplicates/keep": "which copy stays in the data",
    f"POST {API}curation/versions/keep": "which version stays in the data",
    f"POST {API}fit/checks": "the app itself decides here",
    f"POST {API}fit/verdicts": "the app itself decides here",
}


def test_a_program_approves_nothing(behind_the_gate: TeamServer, paths: Paths) -> None:
    """Even if a mistake gave it every role: what lets something through needs a person."""
    server = behind_the_gate
    server.everywhere("script", *Role)
    server.programs.add("script")
    refused = set()
    every = [(method, path) for method, path, _ in needs(paths, written_down())]
    for method, path in every:
        answer = server.ask("script", method, filled(path))
        if answer.status_code == 403 and "security.person_required" in answer.text:
            refused.add(f"{method} {path}")
    assert {f"{method} {path}" for method, path in every} >= service_accounts.FOR_PEOPLE
    app: Any = server.client.app
    shown = {f"{method} {path}" for method, path, _ in needs(app.openapi()["paths"], {})}
    assert refused == service_accounts.FOR_PEOPLE & shown, "the others belong to hidden modules"


def test_no_new_route_lets_a_program_decide(paths: Paths) -> None:
    """The action in the activity log says what a route does."""
    forgotten = []
    for method, path, need in needs(paths, written_down()):
        name = f"{method} {path}"
        actions = paths[path][method.lower()].get("x-audit")
        if name in service_accounts.FOR_PEOPLE or name in NO_DECISIONS or not need:
            continue
        for_programs = need.right is None or need.right in service_accounts.ALLOWED
        if not for_programs or need.desktop_only or need.login_service:
            continue
        if isinstance(actions, list) and any(DECIDES.search(it.split(".", 1)[1]) for it in actions):
            forgotten.append(f"{name}: {', '.join(actions)}")
    assert not forgotten, (
        "\nThe activity log says that these routes decide something, and a service account could call "
        "them. Add them to FOR_PEOPLE in identity/service_accounts.py, or to NO_DECISIONS here with a "
        "reason:\n" + "\n".join(forgotten)
    )


def test_nobody_gets_to_a_route_that_does_not_say_who_may_call_it(
    behind_the_gate: TeamServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = behind_the_gate
    server.everywhere("ana", *Role)
    described: Any = {"paths": {f"{API}x/things": {"get": {}}}}
    monkeypatch.setattr(server.client.app, "openapi", lambda: described)
    answer = server.ask("ana", "GET", "x/things")
    assert (answer.status_code, answer.json()["code"]) == (403, "security.route_not_allowed")
    answer = server.ask("ana", "GET", "x/others")
    assert answer.status_code == 404


# -- roles ---------------------------------------------------------------------------------------- #


def test_several_roles_are_added_up() -> None:
    grants = [
        Grant(Role.BUILDER, CLAIMS),
        Grant(Role.VIEWER, PAYMENTS),
        Grant(Role.ADMIN, EVERY_PROJECT),
    ]
    assert reach_of(grants, Right.BUILD) == Reach(frozenset({CLAIMS}))
    assert reach_of(grants, Right.REVIEW) == Reach(frozenset({CLAIMS, PAYMENTS}))
    assert reach_of(grants, Right.MANAGE) == EVERYWHERE
    assert reach_of(grants, Right.APPROVE) == NOWHERE
    assert reach_of(grants, Right.LOOK).covers(None)
    assert not reach_of(grants, Right.BUILD).covers(PAYMENTS)
    assert not reach_of(grants, Right.BUILD).covers(None)


@pytest.fixture
def server(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    with running(as_server(settings, monkeypatch), monkeypatch) as opened:
        yield opened


def test_nobody_approves_their_own_work(server: TeamServer) -> None:
    server.add("ben", (Role.BUILDER, CLAIMS), (Role.APPROVER, CLAIMS))
    identity = for_workspace().identity
    with who.acting(server._find("ben")):
        assert identity.can(Right.BUILD, CLAIMS)
        assert identity.can(Right.APPROVE, CLAIMS)
        assert not identity.can(Right.APPROVE, PAYMENTS)
        assert not identity.can(Right.APPROVE)
        identity.check_not_own_work([id_of("ana"), ""])
        with pytest.raises(OwnWorkError):
            identity.check_not_own_work([id_of("ana"), id_of("ben")])


def test_the_app_learns_what_to_hide(server: TeamServer) -> None:
    server.add("ben", (Role.BUILDER, CLAIMS), (Role.VIEWER, PAYMENTS), (Role.ADMIN, EVERY_PROJECT))
    assert server.ask("ben", "GET", "security/my-rights").json() == {
        "everywhere": ["look", "manage"],
        "projects": [
            {"project_id": CLAIMS, "rights": ["look", "read_content", "review", "build", "manage"]},
            {"project_id": PAYMENTS, "rights": ["look", "review", "manage"]},
        ],
        "people_sign_in": True,
        "on_team_server": False,  # the server of this test is played
    }


def test_the_roles_for_the_screens_are_those_of_the_table(server: TeamServer) -> None:
    server.everywhere("ana", Role.VIEWER)
    shown = server.ask("ana", "GET", "security/roles").json()
    assert {it["id"]: set(it["rights"]) for it in shown["roles"]} == {
        role.value: rights for role, rights in MAY.items()
    }
    assert [it["id"] for it in shown["rights"]] == [it.value for it in Right]


def test_the_page_about_the_roles_is_up_to_date() -> None:
    assert roles_page.FILE.read_text("utf-8") == roles_page.page(), (
        "Run: uv run python -m nx_engine.modules.security.identity.roles_page"
    )


def test_the_user_of_the_desktop_app_may_do_everything(client: TestClient) -> None:
    identity = for_workspace().identity
    mine = client.get("/api/v1/security/my-rights").json()
    assert mine == {
        "everywhere": [it.value for it in Right],
        "projects": [],
        "people_sign_in": False,
        "on_team_server": False,
    }
    assert all(identity.can(right) and identity.can(right, CLAIMS) for right in Right)
    identity.check_not_own_work([identity.current().id])


def test_a_role_is_taken_away_during_a_long_job(server: TeamServer, tmp_path: Path) -> None:
    """The job goes on. What the person asks for from now on is refused."""
    server.add("ben", (Role.BUILDER, CLAIMS))
    done = tmp_path / "done"
    in_claims = Reach(frozenset({CLAIMS}))  # the gate would find it out from the route
    with who.acting(server._find("ben")), who.reaching(in_claims):
        job = jobs.submit("security.wait_for_test", {"until": str(done)}, CLAIMS)
    assert server.ask("ben", "GET", f"core/jobs/{job}").status_code == 200
    server.add("ben", (Role.VIEWER, CLAIMS))
    answer = server.ask("ben", "POST", f"core/jobs/{job}/cancel")
    assert (answer.status_code, answer.json()["code"]) == (403, "security.right_required")
    assert answer.json()["detail"] == "Only a Builder may do this."
    done.touch()
    assert jobs.wait(job, 60).state is jobs.JobState.SUCCEEDED


def test_a_refusal_says_who_may_do_it_and_is_logged_once(server: TeamServer) -> None:
    server.everywhere("ana", Role.ADMIN)
    server.add("ben", (Role.ADMIN, CLAIMS), (Role.VIEWER, PAYMENTS))
    asked = [
        ("ana", "sources/documents", "Admins do not read documents and training data. Only a Builder or Approver may do this."),
        ("ben", "security/secrets", "All projects share this. Only an Admin may do this, with that role for every project."),
        ("ana", "security/workspace-key", "This works only in the app on one computer, not on a team server."),
    ]  # fmt: skip
    for name, path, detail in asked:
        for _ in range(3):
            answer = server.ask(name, "GET", path)
            assert (answer.status_code, answer.json()["detail"]) == (403, detail)
    entries = for_workspace().audit.search(AuditFilter(action="security.request_refused")).entries
    assert [it.object_id for it in reversed(entries)] == [
        f"GET {API}{path}" for _, path, _ in asked
    ]
    assert entries[1].details == {
        "needs": "manage everywhere",
        "roles": "admin in 1 projects, viewer in 1 projects",
    }
    assert entries[1].actor.id == id_of("ben")


# -- training content and Admins ---------------------------------------------------------------- #

TEXTS = {
    "answer", "content", "document_name", "excerpt", "messages", "passages", "prompt", "question",
    "reference", "text", "worse_answer",
}  # fmt: skip
"""Names of fields that hold what somebody wrote in a document, a test or a training row."""
LICENCE, REPORT, COLUMNS = "a licence", "a sentence of the app", "names of columns or counts"
INSTRUCTION = "the instruction that a model gets, which counts as a setting"
NO_TRAINING_CONTENT = {
    "GET catalogue/models/{model_id}": LICENCE,
    "POST catalogue/import/look": LICENCE,
    "POST catalogue/check": LICENCE,
    "GET catalogue/approvals": LICENCE,
    "POST catalogue/approvals": LICENCE,
    "POST catalogue/approvals/statement": LICENCE,
    "POST catalogue/approvals/{approval_id}/revoke": LICENCE,
    "GET compute/probe/support-copy": "facts about the server",
    "GET cost/counting-rule": "the rule for counting model lines",
    "POST cost/counting-rule": "the rule for counting model lines",
    "GET datasets/versions/{version_id}/imports": COLUMNS,
    "GET datasets/versions/{version_id}/passages": COLUMNS,
    "GET datasets/versions/{version_id}/shared-review": "points of the rubric, a rule for judging",
    "GET training/options": REPORT,
    "GET distill/options": COLUMNS,
    "GET evaluation/runs": INSTRUCTION,
    "GET evaluation/runs/{run_id}": INSTRUCTION,
    "GET fit/usage/imports": REPORT,
    "GET fit/usage/imports/{import_id}": REPORT,
    "GET fit/usage/ranking": REPORT,
    "GET fit/estimates": REPORT,
    "GET fit/estimates/{estimate_id}": REPORT,
    "GET fit/baselines": REPORT,
    "GET fit/watch": REPORT,
    "GET fit/alerts": REPORT,
    "GET fit/checks": REPORT,
    "GET fit/verdicts": INSTRUCTION,
    "GET fit/verdicts/{verdict_id}": INSTRUCTION,
    "GET fit/verdicts/questions": REPORT,
    "GET monitoring/lines/{line_id}/refresh": REPORT,
    "GET monitoring/lines/{line_id}/refreshes": REPORT,
    "GET monitoring/refreshes/{refresh_id}": REPORT,
    "GET pricing/import-template": "an empty table",
    "GET projects/home/value": REPORT,
    "GET cost/savings/{month}": "a rule of the method, and a note about a number",
    "GET cost/savings/{month}/lines/{line_id}": "a note about a number",
    "GET router/policy/draft/review": REPORT,
    "GET router/policy/compare": REPORT,
    "GET security/licences/{number}": LICENCE,
    "GET sources/kinds/{kind}/guide": "our own guide",
    "GET sources/connections": "whether files are missing",
    "GET sources/connections/{source_id}": "whether files are missing",
}
"""Routes that an Admin may call although a field has such a name, and what it is. A new route says it
in its own file: `openapi_extra={"x-right": "look", "x-no-training-content": "a licence"}`."""


def _names(schema: Any, schemas: Mapping[str, Any], seen: frozenset[str] = frozenset()) -> set[str]:
    found: set[str] = set()
    if isinstance(schema, list):
        return found.union(*(_names(it, schemas, seen) for it in schema))
    if not isinstance(schema, dict):
        return found
    if ref := schema.get("$ref"):
        name = str(ref).rpartition("/")[2]
        return found if name in seen else _names(schemas[name], schemas, seen | {name})
    for name, inner in schema.get("properties", {}).items():
        found |= {name} | _names(inner, schemas, seen)
    for part in ("items", "anyOf", "oneOf", "allOf", "additionalProperties"):
        found |= _names(schema.get(part), schemas, seen)
    return found


def test_admins_do_not_read_training_content(paths: Paths, app_description: Any) -> None:
    schemas = app_description["components"]["schemas"]
    open_to_admins, not_logged = {}, []
    for method, path, need in needs(paths, written_down()):
        if need is None or need.desktop_only:
            continue
        route = paths[path][method.lower()]
        for status, answer in route["responses"].items():
            if status.startswith("2") and not route.get("x-no-training-content"):
                names = _names(
                    [it.get("schema") for it in answer.get("content", {}).values()], schemas
                )
                if not (found := names & TEXTS):
                    continue
                if need.right is None or need.right.value in MAY[Role.ADMIN]:
                    open_to_admins[f"{method} {path.removeprefix(API)}"] = sorted(found)
                elif method == "GET" and need.right not in SHOWS_TEXTS:
                    not_logged.append(path)
    unexplained = {
        route: names for route, names in open_to_admins.items() if route not in NO_TRAINING_CONTENT
    }
    assert not unexplained, (
        "Admins do not read training content. Give these routes the right `read_content`, or say "
        'what the text is: openapi_extra={"x-no-training-content": "..."}'
    )
    assert not not_logged, "Whoever reads this is not in the activity log: see audit/reads.py"


# -- folders of the server ------------------------------------------------------------------------ #


def test_only_an_admin_of_the_whole_server_names_a_folder_of_it(server: TeamServer) -> None:
    server.add("ben", (Role.BUILDER, CLAIMS))
    source = {
        "project_id": CLAIMS,
        "name": "x",
        "kind": "local_folder",
        "settings": {"folder": "/etc"},
    }
    answer = server.ask("ben", "POST", "sources/connections", json=source)
    assert (answer.status_code, answer.json()["code"]) == (403, "security.right_required")
    assert "folder on the server" in answer.json()["detail"]


def _is_a_place(name: str, schema: Any) -> bool:
    kinds = [schema, *schema.get("anyOf", [])]
    return any(it.get("format") == "path" for it in kinds) or name in {
        "data_folder",
        "certificate_file",
    }


@pytest.fixture(scope="module")
def app_description(tmp_path_factory: pytest.TempPathFactory) -> Any:
    settings = Settings(data_dir=tmp_path_factory.mktemp("data"))
    app: FastAPI = create_app(with_all_modules(settings))
    return app.openapi()


def test_no_other_route_takes_a_folder(paths: Paths, app_description: Any) -> None:
    schemas = app_description["components"]["schemas"]
    for method, path, need in needs(paths, written_down()):
        body = paths[path][method.lower()].get("requestBody", {}).get("content", {})
        ref = body.get("application/json", {}).get("schema", {}).get("$ref", "")
        fields = schemas.get(ref.rpartition("/")[2], {}).get("properties", {})
        if not any(_is_a_place(name, schema) for name, schema in fields.items()):
            continue
        assert need is not None
        whole = need.right is Right.MANAGE and need.everywhere
        assert whole or need.desktop_only or f"{method} {path}" in places.NAMED, f"{method} {path}"


def test_every_kind_of_source_that_reads_this_computer_is_known(server: TeamServer) -> None:
    server.everywhere("ana", Role.VIEWER)
    kinds = server.ask("ana", "GET", "sources/kinds").json()
    local = {
        it["kind"] for it in kinds if it["is_local"] and it["settings_schema"].get("properties")
    }
    assert local <= places.LOCAL_SOURCES


def test_need_from_reads_what_it_writes(paths: Paths) -> None:
    for _, _, need in needs(paths, written_down()):
        assert need_from(str(need)) == need
