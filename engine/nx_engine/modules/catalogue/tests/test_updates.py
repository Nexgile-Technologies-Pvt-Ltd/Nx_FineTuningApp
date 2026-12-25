"""Newer lists of models: what they change, whom that affects, and what goes on (CAT-6)."""

from __future__ import annotations

import base64
import json
from collections import Counter
from datetime import date, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nx_engine.contracts.catalogue import (
    TOPIC_TERMS_CHANGED,
    DecisionCode,
    LicenceClass,
    LicenceDecision,
    Purpose,
)
from nx_engine.contracts.router import ModelKind as RouteKind
from nx_engine.contracts.security import EgressPurpose
from nx_engine.core.db import Database
from nx_engine.fakes.projects import (
    ARCHIVED_LINE_ID,
    CLAIMS_LINE_ID,
    FRAUD_LINE_ID,
    SERVICE_LINE_ID,
)
from nx_engine.modules.catalogue.records import RuleEffect, RuleField, Scope
from nx_engine.modules.catalogue.updates import make
from nx_engine.modules.catalogue.updates.records import ItemKind, ItemState, ListSource
from nx_engine.modules.catalogue.updates.signed import (
    UpdateError,
    UpdateNeedsNewAppError,
    UpdateNotTrustedError,
    development_key,
    open_signed,
    public_part,
    sign,
    trusted_keys,
)
from nx_engine.modules.catalogue.updates.terms import ChangeKind, TermsDirection, from_json, to_json
from nx_engine.modules.catalogue.updates.watch import (
    DecisionNotValidError,
    ItemNotFoundError,
    NoAddressError,
    OlderListError,
    StillNotAllowedError,
    UpdateAwayError,
)

from .support import CLAUDE, OPEN
from .updates_support import (
    APACHE,
    CLAUDES,
    CLOSED,
    KEY,
    KEY_ID,
    LIMITED,
    ListOf,
    UpdatesWorld,
    names,
)

QWEN = "qwen3.8-27b"


@pytest.fixture
def world(workspace: Database) -> UpdatesWorld:
    return UpdatesWorld()


def newer(day: str = "2027-01-10") -> ListOf:
    return ListOf().on(day)


# --- whom a change affects ---------------------------------------------------


def test_a_changed_licence_lists_exactly_the_affected_lines(world: UpdatesWorld) -> None:
    check = world.catalogue.licence_check
    assert check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID).allowed
    assert check(OPEN, Purpose.TEACHER, line_id=CLAIMS_LINE_ID).allowed
    assert check(QWEN, Purpose.BASE, line_id=FRAUD_LINE_ID).allowed
    assert check(OPEN, Purpose.BASE, line_id=ARCHIVED_LINE_ID).allowed
    assert check(OPEN, Purpose.BASE, line_id=FRAUD_LINE_ID, only_look=True).allowed
    world.version("run-1", OPEN, SERVICE_LINE_ID)  # no run of ours, so nothing was noted

    change, items = world.the_change(newer().licence(OPEN, CLOSED))

    assert change.kind is ChangeKind.TERMS
    assert change.model_ids == (OPEN,)
    assert change.direction is TermsDirection.STRICTER
    assert change.is_warning
    assert sorted(names(items)) == sorted(
        [(CLAIMS_LINE_ID, "base"), (CLAIMS_LINE_ID, "teacher"), (SERVICE_LINE_ID, "base")]
    )
    for item in items:
        assert item.state is ItemState.OPEN
        assert item.affected.before is DecisionCode.ALLOWED
        assert item.affected.after is DecisionCode.UNKNOWN_TERMS
    assert (TOPIC_TERMS_CHANGED, {"change_id": change.id}) in world.published
    told = {data["project_id"]: data["open"] for _, data in world.published if "project_id" in data}
    waiting = Counter(item.affected.project_id for item in items)
    assert told == waiting

    world.published.clear()
    mine = items[0].affected.project_id
    world.updates.accept(items[0].id, "It is only a test.", "Dana Example")
    assert world.published == [
        (
            TOPIC_TERMS_CHANGED,
            {"change_id": change.id, "project_id": mine, "open": waiting[mine] - 1},
        )
    ]


def test_a_version_that_answers_counts_for_the_model_it_is_built_on(world: UpdatesWorld) -> None:
    version = world.version("run-1", OPEN, CLAIMS_LINE_ID)
    assert world.catalogue.licence_check(
        version, Purpose.JUDGE_REPORTING, line_id=FRAUD_LINE_ID
    ).allowed
    _, items = world.the_change(newer().licence(OPEN, CLOSED))
    assert sorted(names(items)) == sorted(
        [(CLAIMS_LINE_ID, "base"), (FRAUD_LINE_ID, "judge_reporting")]
    )
    assert {item.affected.model_id for item in items} == {OPEN}


def test_new_terms_of_a_provider_are_one_change_for_all_its_models(world: UpdatesWorld) -> None:
    world.approve_everywhere()
    assert world.catalogue.licence_check(CLAUDE, Purpose.TEACHER, line_id=CLAIMS_LINE_ID).allowed
    kept = world.dataset(CLAUDE, CLAIMS_LINE_ID)
    world.dataset(OPEN, CLAIMS_LINE_ID, terms="2.0")
    route = world.route(CLAUDE, RouteKind.FRONTIER, FRAUD_LINE_ID)

    change, items = world.the_change(
        newer().terms("anthropic-commercial", version="effective 2027-01-05")
    )

    assert set(change.model_ids) == CLAUDES
    assert change.direction is TermsDirection.OTHER
    assert change.is_warning
    assert names(items) == [(CLAIMS_LINE_ID, "teacher")]
    assert names(items, ItemKind.DATASET) == [(kept, "teacher")]
    assert names(items, ItemKind.ROUTE) == [(route, "judge_reporting")]
    # The approval has an end of its own, so it goes on, and the gate says what is different.
    decision = world.catalogue.licence_check(CLAUDE, Purpose.TEACHER, line_id=CLAIMS_LINE_ID)
    assert decision.allowed
    assert decision.terms_version == "effective 2027-01-05"
    assert any("They are now “effective 2027-01-05”" in one for one in decision.warnings)


def test_a_link_or_a_day_of_reading_is_no_change(world: UpdatesWorld) -> None:
    same = {**APACHE, "read_on": "2027-01-09", "url": "https://licences.example/apache"}
    taken = world.take(newer().licence(OPEN, same))
    assert taken.is_new
    assert taken.changes == ()
    licence = world.catalogue.get_model(OPEN).weights_licence
    assert licence is not None
    assert licence.read_on == date(2027, 1, 9)


# --- the day on which a model is switched off --------------------------------


def test_models_that_are_switched_off_within_90_days_are_shown(world: UpdatesWorld) -> None:
    check = world.catalogue.licence_check
    assert check(CLAUDE, Purpose.JUDGE_REPORTING, line_id=CLAIMS_LINE_ID).allowed
    today = world.now.date()
    in_time = (today + timedelta(days=90)).isoformat()
    later = (today + timedelta(days=91)).isoformat()
    taken = world.take(newer().retires(CLAUDE, in_time).retires("gpt-6-luna", later))
    assert {change.kind for change in taken.changes} == {ChangeKind.RETIREMENT}

    (soon,) = world.updates.switched_off_soon()
    assert soon.model.id == CLAUDE
    assert soon.on.isoformat() == in_time
    assert soon.line_names == ("Sample: Claims triage",)

    items = [item for change in taken.changes for item in world.items(change)]
    assert names(items) == [(CLAIMS_LINE_ID, "judge_reporting")]
    assert items[0].affected.before is None, "the terms are the same, so the gate has no part"

    world.now += timedelta(days=1)
    assert [one.model.id for one in world.updates.switched_off_soon()] == [CLAUDE, "gpt-6-luna"]
    world.now += timedelta(days=100)
    assert [one.model.id for one in world.updates.switched_off_soon()] == [CLAUDE], (
        "after the day only a model that a line still uses matters"
    )


def test_a_later_day_or_none_is_a_note(world: UpdatesWorld) -> None:
    world.catalogue.licence_check(CLAUDE, Purpose.JUDGE_REPORTING, line_id=CLAIMS_LINE_ID)
    first, _ = world.the_change(newer("2027-01-10").retires(CLAUDE, "2027-03-01"))
    second, items = world.the_change(newer("2027-01-11").retires(CLAUDE, "2027-09-01"))
    assert first.is_warning
    assert not second.is_warning
    assert second.direction is TermsDirection.MORE_OPEN
    assert [item.state for item in items] == [ItemState.NOTED]


# --- what goes on ------------------------------------------------------------


def test_a_list_never_changes_a_live_route(world: UpdatesWorld) -> None:
    """`router` asks for each route again and again, without a project or a line."""
    version = world.version("run-1", OPEN, CLAIMS_LINE_ID)
    world.route(version, RouteKind.TUNED, CLAIMS_LINE_ID)
    world.route(QWEN, RouteKind.OPEN)
    world.route(CLAUDE, RouteKind.FRONTIER)
    before = list(world.targets)
    asked = [
        (version, Purpose.BASE),
        (QWEN, Purpose.BASE),
        (CLAUDE, Purpose.JUDGE_REPORTING),
    ]
    check = world.catalogue.licence_check
    assert all(check(*one).allowed for one in asked)

    worse = newer().licence(OPEN, CLOSED).licence(QWEN, LIMITED)
    taken = world.take(worse.terms("anthropic-commercial", **{"class": "unknown"}))

    assert world.targets == before
    for one in asked:
        decision = check(*one)
        assert decision.allowed, one
        assert "This was there before, so it goes on." in decision.warnings[-1]
        assert "2026-12-25" in decision.warnings[-1]
    routes = [i for c in taken.changes for i in world.items(c) if i.affected.kind is ItemKind.ROUTE]
    assert len(routes) == 3
    # `serving` asks for the version with its line, for example after a restart.
    assert check(version, Purpose.BASE, line_id=CLAIMS_LINE_ID).allowed
    # Whoever restarts the app gets the same answers.
    world.catalogue = world.open()
    world.updates.open()
    assert all(world.catalogue.licence_check(*one).allowed for one in asked)


def test_a_new_route_does_not_get_the_terms_of_an_old_one(world: UpdatesWorld) -> None:
    """The models have the same name here, and only the ID of the route tells them apart."""
    old = world.route(QWEN, RouteKind.OPEN)
    world.take(newer().licence(QWEN, LIMITED))
    new = world.route(QWEN, RouteKind.OPEN)

    def check(route_id: str | None) -> LicenceDecision:
        return world.catalogue.licence_check(QWEN, Purpose.BASE, route_id=route_id)

    assert "This was there before, so it goes on." in check(old).warnings[-1]
    refused = check(new)
    assert not refused.allowed
    assert refused.code is DecisionCode.CONDITION_NOT_CONFIRMED
    assert check(None).allowed, "whoever does not name the route gets the answer of any route"
    world.catalogue = world.open()
    world.updates.open()
    assert (check(old).allowed, check(new).allowed) == (True, False), "also after a restart"


def test_everything_new_gets_the_new_terms(world: UpdatesWorld) -> None:
    old = world.version("run-1", OPEN, CLAIMS_LINE_ID)
    assert world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID).allowed
    world.take(newer().licence(OPEN, CLOSED))
    check = world.catalogue.licence_check
    assert not check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID, job_id="a-new-run").allowed
    assert not check(OPEN, Purpose.BASE).allowed, "no route leads to it, so nothing was there"
    assert not check(old, Purpose.TEACHER, line_id=CLAIMS_LINE_ID).allowed
    assert not check(old, Purpose.BASE, line_id=CLAIMS_LINE_ID, only_look=True).allowed
    world.now += timedelta(hours=1)
    assert not check(world.version("run-2", OPEN, CLAIMS_LINE_ID), Purpose.BASE).allowed


def test_a_run_that_started_before_may_finish(world: UpdatesWorld) -> None:
    check = world.catalogue.licence_check
    for purpose in (Purpose.BASE, Purpose.TEACHER):
        assert check(OPEN, purpose, line_id=CLAIMS_LINE_ID, job_id="run-1").allowed
    world.take(newer().licence(OPEN, CLOSED))
    assert check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID, job_id="run-1").allowed
    assert not check(OPEN, Purpose.TEACHER, line_id=CLAIMS_LINE_ID, job_id="run-1").allowed, (
        "each new answer would be written under the new terms"
    )


def test_a_rule_of_the_user_after_the_change_wins(world: UpdatesWorld) -> None:
    version = world.version("run-1", OPEN, CLAIMS_LINE_ID)
    world.take(newer().licence(OPEN, CLOSED))
    assert world.catalogue.licence_check(version, Purpose.BASE).allowed
    world.now += timedelta(hours=1)
    world.catalogue.add_rule(
        world.catalogue.draft_rule(
            RuleEffect.BLOCK,
            RuleField.LICENCE,
            str(CLOSED["name"]),
            "A sample reason.",
            Scope.workspace(),
        )
    )
    decision = world.catalogue.licence_check(version, Purpose.BASE)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE


# --- more open, and taken back -----------------------------------------------


def test_a_more_open_licence_is_a_note_and_no_warning(world: UpdatesWorld) -> None:
    world.approve_everywhere()
    world.catalogue.licence_check(CLAUDE, Purpose.TEACHER, line_id=CLAIMS_LINE_ID)
    change, items = world.the_change(
        newer().terms("anthropic-commercial", **{"class": "permissive"}, version="sample-open")
    )
    assert change.direction is TermsDirection.MORE_OPEN
    assert not change.is_warning
    assert [item.state for item in items] == [ItemState.NOTED]
    assert all("project_id" not in data for _, data in world.published)


def test_a_more_open_licence_that_a_rule_blocks_is_a_warning(world: UpdatesWorld) -> None:
    world.catalogue.add_rule(
        world.catalogue.draft_rule(
            RuleEffect.BLOCK, RuleField.LICENCE, "MIT", "A sample reason.", Scope.workspace()
        )
    )
    world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID)
    change, items = world.the_change(newer().licence(OPEN, {**APACHE, "name": "MIT"}))
    assert change.is_warning
    assert items[0].affected.after is DecisionCode.BLOCKED_BY_RULE


def test_a_change_that_is_taken_back_shows_both_steps(world: UpdatesWorld) -> None:
    world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID)
    first, _ = world.the_change(newer("2027-01-10").licence(OPEN, CLOSED))
    second, items = world.the_change(newer("2027-01-11"))
    assert [change.id for change, _ in world.updates.changes()] == [second.id, first.id]
    assert second.takes_back == first.id
    assert not second.is_warning
    assert [item.state for item in items] == [ItemState.NOTED]
    assert [item.state for item in world.items(first)] == [ItemState.TAKEN_BACK]
    assert world.catalogue.licence_check(OPEN, Purpose.BASE).allowed
    with pytest.raises(DecisionNotValidError):
        world.updates.accept(world.items(first)[0].id, "Too late.")


def test_a_second_change_asks_once_and_not_twice(world: UpdatesWorld) -> None:
    world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID)
    first, _ = world.the_change(newer("2027-01-10").licence(OPEN, LIMITED))
    second, items = world.the_change(newer("2027-01-11").licence(OPEN, CLOSED))
    assert [item.state for item in world.items(first)] == [ItemState.NEWER_CHANGE]
    assert [item.state for item in items] == [ItemState.OPEN]
    assert second.takes_back is None


# --- decisions ---------------------------------------------------------------


def test_the_owner_checks_again(world: UpdatesWorld) -> None:
    world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID)
    _, (item,) = world.the_change(newer().licence(OPEN, LIMITED))
    with pytest.raises(StillNotAllowedError, match="only below a sample size"):
        world.updates.check_again(item.id)
    world.catalogue.confirm_condition(OPEN, "sample-limit")
    checked = world.updates.check_again(item.id)
    assert checked.state is ItemState.CHECKED
    assert checked.decided_by == "Local user"
    assert world.security.audit.actions()[-1] == "catalogue.change_decided"


def test_the_owner_replaces_the_model_and_nothing_else_changes(world: UpdatesWorld) -> None:
    version = world.version("run-1", OPEN, CLAIMS_LINE_ID)
    _, (item,) = world.the_change(newer().licence(OPEN, CLOSED))
    catalogue = world.catalogue
    with pytest.raises(DecisionNotValidError):
        world.updates.replace_model(item.id, catalogue.get_model(OPEN), "")
    decided = world.updates.replace_model(item.id, catalogue.get_model(QWEN), "At the next run.")
    assert (decided.state, decided.replacement_id) == (ItemState.REPLACE, QWEN)
    assert catalogue.licence_check(version, Purpose.BASE).allowed


def test_the_owner_accepts_with_a_reason(world: UpdatesWorld) -> None:
    world.version("run-1", OPEN, CLAIMS_LINE_ID)
    _, (item,) = world.the_change(newer().licence(OPEN, CLOSED))
    with pytest.raises(DecisionNotValidError, match="no reason"):
        world.updates.accept(item.id, "  ")
    accepted = world.updates.accept(item.id, "Our contract\nsays otherwise.")
    assert accepted.state is ItemState.ACCEPTED
    assert accepted.reason == "Our contract says otherwise."
    with pytest.raises(ItemNotFoundError):
        world.updates.accept("nobody-knows", "A reason.")


def test_counsel_decides_about_a_dataset_from_before(world: UpdatesWorld) -> None:
    world.approve_everywhere()
    world.dataset(CLAUDE, CLAIMS_LINE_ID)
    row = world.dataset_versions[0]
    _, (item,) = world.the_change(
        newer().terms("anthropic-commercial", version="effective 2027-01-05")
    )
    assert item.affected.terms_version == "effective 2025-06-17"
    assert world.dataset_versions == [row], "the rows keep their version of the terms"
    with pytest.raises(DecisionNotValidError, match="legal question"):
        world.updates.accept(item.id, "They were made before.")
    with pytest.raises(DecisionNotValidError):
        world.updates.replace_model(item.id, world.catalogue.get_model(OPEN), "")
    decided = world.updates.accept(item.id, "They were made before.", "Sample Counsel")
    assert decided.decided_by == "Sample Counsel"


def test_a_model_that_is_switched_off_stays_a_task_until_somebody_decides(
    world: UpdatesWorld,
) -> None:
    world.catalogue.licence_check(CLAUDE, Purpose.JUDGE_REPORTING, line_id=CLAIMS_LINE_ID)
    _, (item,) = world.the_change(newer().retires(CLAUDE, "2027-03-01"))
    with pytest.raises(StillNotAllowedError, match="still switched off on 2027-03-01"):
        world.updates.check_again(item.id)


# --- the file ----------------------------------------------------------------


def test_a_list_comes_from_a_file_without_a_connection(world: UpdatesWorld) -> None:
    world.security.egress.offline = True
    assert not world.updates.is_old()
    taken = world.take(newer())
    assert (taken.list.source, taken.list.key_id) == (ListSource.FILE, KEY_ID)
    assert world.catalogue.installed.released_on == date(2027, 1, 10)
    assert "catalogue.list_taken" in world.security.audit.actions()
    world.now += timedelta(days=120)
    assert world.updates.is_old()


def test_the_same_list_twice_and_an_older_one(world: UpdatesWorld) -> None:
    file = newer().licence(OPEN, CLOSED)
    assert world.take(file).is_new
    again = world.take(file)
    assert not again.is_new
    assert len(world.updates.changes()) == 1
    with pytest.raises(OlderListError, match="already uses one from 2027-01-10"):
        world.take(newer("2027-01-09"))
    assert not world.catalogue.licence_check(OPEN, Purpose.BASE).allowed
    assert world.take(newer().on("2027-01-10", edition=2)).is_new, "a second one on the same day"


def test_only_our_signature_counts(world: UpdatesWorld) -> None:
    good = json.loads(newer().signed())
    changed = {**good, "catalogue": good["catalogue"].replace("Apache-2.0", "MIT")}
    unknown = {**good, "key": "nx-somebody"}
    broken = {**good, "ed25519": "not base64!"}
    other = Ed25519PrivateKey.generate()
    forged = json.loads(sign(good["catalogue"], KEY_ID, other))
    for one in (changed, unknown, broken, forged):
        with pytest.raises(UpdateNotTrustedError):
            world.updates.take(json.dumps(one).encode())
    for text in (b"", b"[]", b"{}", b"\xff\xfe", b"[" * 100_000, json.dumps(good["key"]).encode()):
        with pytest.raises(UpdateError):
            world.updates.take(text)
    with pytest.raises(UpdateNeedsNewAppError):
        world.updates.take(json.dumps({**good, "version": 2}).encode())
    assert len(world.updates.lists()) == 1


def test_a_list_changes_terms_and_dates_and_nothing_else(world: UpdatesWorld) -> None:
    """A list cannot point a model at other files, and it brings no models: those need the
    lists of their files, which come with a new version of the app."""
    before = world.catalogue.get_model(OPEN)
    file = newer().licence(OPEN, CLOSED)
    for model in file.data["models"]:
        if model["id"] == OPEN:
            model["revision"] = "f" * 40
            model["repository"] = "somebody/else"
    extra = json.loads(json.dumps(file.data["models"][1]))
    file.data["models"].append({**extra, "id": "sample-new-model", "aliases": []})
    taken = world.take(file)
    after = world.catalogue.get_model(OPEN)
    assert (after.repository, after.revision) == (before.repository, before.revision)
    assert after.weights_licence is not None
    assert after.weights_licence.licence_class is LicenceClass.UNKNOWN
    assert taken.unknown_models == ("sample-new-model",)
    assert world.catalogue.find("sample-new-model") is None


def test_terms_survive_the_way_into_the_database(world: UpdatesWorld) -> None:
    for entry in world.catalogue.installed.entries.values():
        from nx_engine.modules.catalogue.updates.terms import terms_of

        terms = terms_of(entry)
        assert from_json(entry.id, json.loads(json.dumps(to_json(terms)))) == terms


# --- with a new version of the app -------------------------------------------


def test_a_new_version_of_the_app_brings_changes_too(world: UpdatesWorld) -> None:
    from nx_engine.modules.catalogue.installed import read_catalogue

    world.catalogue.licence_check(OPEN, Purpose.BASE, line_id=CLAIMS_LINE_ID)
    world.now += timedelta(days=20)
    next_app = read_catalogue(newer().licence(OPEN, CLOSED).data)
    updates = world.updates
    updates._installed = updates._current = next_app
    updates._newest = None
    updates.open()
    ((change, items),) = updates.changes()
    assert change.model_ids == (OPEN,)
    assert names(items) == [(CLAIMS_LINE_ID, "base")]
    assert [one.source for one in updates.lists()] == [ListSource.APP, ListSource.APP]


def test_the_list_that_came_with_the_app_is_no_change(world: UpdatesWorld) -> None:
    world.updates.open()
    assert world.updates.lists()[0].source is ListSource.APP
    assert "catalogue.list_taken" not in world.security.audit.actions()


def test_a_start_with_an_older_app_keeps_the_newer_list(world: UpdatesWorld) -> None:
    world.take(newer().licence(OPEN, CLOSED))
    world.catalogue = world.open()
    world.updates.open()
    assert world.catalogue.installed.released_on == date(2027, 1, 10)
    assert not world.catalogue.licence_check(OPEN, Purpose.BASE).allowed
    assert len(world.updates.lists()) == 2, "a start alone writes nothing"


# --- the address -------------------------------------------------------------

URL = "https://lists.example/nx/list.json"


def serve(world: UpdatesWorld, answer: httpx.Response | Exception) -> list[str]:
    asked: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, content=answer.content)

    world.security.egress.respond = respond
    world.security.egress.names["lists.example"] = ["93.184.215.14"]
    return asked


def test_the_app_looks_once_a_day_by_itself(world: UpdatesWorld) -> None:
    asked = serve(world, httpx.Response(200, content=newer().signed()))
    world.updates.look_if_due()
    assert asked == [], "without an address the app asks nobody"
    with pytest.raises(NoAddressError):
        world.updates.look()
    world.updates.set_address(URL)
    world.updates.look_if_due()
    world.now += timedelta(hours=23)
    world.updates.look_if_due()
    assert asked == [URL]
    world.now += timedelta(hours=1)
    world.updates.look_if_due()
    assert asked == [URL, URL]
    assert world.updates.lists()[0].source is ListSource.ADDRESS
    address = world.updates.address()
    assert address is not None
    assert (address.looked_at, address.problem) == (world.now, None)


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (httpx.Response(404), "lists.example answers with the error 404."),
        (httpx.ConnectError("no way"), "lists.example does not answer."),
        (httpx.Response(200, content=b"<html>"), "This file is not a list of models"),
    ],
)
def test_a_problem_with_the_address_is_kept_and_the_old_list_stays(
    world: UpdatesWorld, answer: httpx.Response | Exception, problem: str
) -> None:
    serve(world, answer)
    world.updates.set_address(URL)
    with pytest.raises((UpdateAwayError, UpdateError)):
        world.updates.look()
    address = world.updates.address()
    assert address is not None and address.problem is not None
    assert address.problem.startswith(problem)
    assert world.catalogue.installed.released_on == date(2026, 12, 25)
    world.now += timedelta(days=1)
    world.updates.look_if_due()  # the clock goes on


def test_the_permission_comes_and_goes_with_the_address(world: UpdatesWorld) -> None:
    def allowed() -> list[str]:
        rules = world.security.egress.rules()
        return [r.host for r in rules if r.purpose is EgressPurpose.LIST_UPDATE]

    world.updates.set_address(URL)
    assert allowed() == ["lists.example"]
    world.updates.set_address("https://other.example/list.json")
    assert allowed() == ["other.example"]
    world.updates.remove_address()
    assert allowed() == []
    assert world.updates.address() is None


# --- the tool that makes the file --------------------------------------------


def test_the_tool_signs_the_list_of_this_checkout(tmp_path_factory: pytest.TempPathFactory) -> None:
    folder = tmp_path_factory.mktemp("signing é")
    out, key = folder / "list.json", folder / "keys" / "development.key"
    assert make.main([str(out), "--development-key", str(key)]) == 0
    keys = {"development": public_part(development_key(key))}
    found, key_id = open_signed(out.read_bytes(), keys)
    assert (found.released_on, key_id) == (date(2026, 12, 25), "development")
    with pytest.raises(UpdateNotTrustedError):
        open_signed(out.read_bytes(), trusted_keys())


def test_the_tool_refuses_a_key_that_no_app_trusts(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.hazmat.primitives import serialization

    pem = KEY.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"a sample password"),
    )
    monkeypatch.setenv("NX_RELEASE_KEY", pem.decode())
    monkeypatch.setenv("NX_RELEASE_KEY_PASSWORD", "a sample password")
    with pytest.raises(SystemExit, match="No app trusts the key"):
        make.release_key()


def test_the_trusted_keys_can_be_read() -> None:
    for value in trusted_keys().values():
        assert len(base64.b64decode(value, validate=True)) == 32
