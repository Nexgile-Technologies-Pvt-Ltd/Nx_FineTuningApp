"""Keys: the module and its stand-in do the same."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest
from nx_engine.contracts.api import (
    LONGEST_DAYS,
    Api,
    KeyEndedError,
    KeyEndInvalidError,
    KeyNameMissingError,
    KeyNotFoundError,
    KeyWrongError,
)
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import db, registry
from nx_engine.core.db import Database
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.api import FakeApi
from nx_engine.modules.api.models import KeyRow
from nx_engine.modules.api.service import TELL_EVERY, ApiService, Refusals
from sqlalchemy import select

DAY = timedelta(days=1)


@pytest.fixture(params=[ApiService, FakeApi], ids=["real", "fake"])
def api(request: pytest.FixtureRequest, workspace: Database) -> Api:
    make: Callable[[], Api] = request.param
    return make()


def test_a_key_is_shown_once(api: Api) -> None:
    made = api.make_key("  Night   upload ", utc_now() + 90 * DAY)
    assert made.info.name == "Night upload"
    assert made.key.endswith(made.info.ending)
    assert len(made.info.ending) == 4
    assert api.list_keys() == [made.info]
    assert made.key not in str(api.list_keys())


def test_keys_are_listed_newest_first(api: Api) -> None:
    names = [api.make_key(name, utc_now() + DAY).info.name for name in ("One", "Two", "Three")]
    assert [key.name for key in api.list_keys()] == names[::-1]


@pytest.mark.parametrize("days", [-1, 0, LONGEST_DAYS + 1])
def test_a_key_ends_in_the_future_and_not_too_late(api: Api, days: int) -> None:
    with pytest.raises(KeyEndInvalidError):
        api.make_key("Night upload", utc_now() + days * DAY)
    assert api.list_keys() == []


def test_a_key_needs_a_name(api: Api) -> None:
    with pytest.raises(KeyNameMissingError):
        api.make_key("  ", utc_now() + DAY)


def test_a_key_is_taken_back_once_and_for_good(api: Api) -> None:
    key = api.make_key("Night upload", utc_now() + DAY).info
    gone = api.take_back_key(key.id)
    assert gone.taken_back_at is not None
    assert api.take_back_key(key.id) == gone
    assert api.list_keys() == [gone]
    with pytest.raises(KeyNotFoundError):
        api.take_back_key(new_id())


def test_only_the_digest_is_stored(workspace: Database) -> None:
    service = ApiService()
    made = service.make_key("Night upload", utc_now() + DAY)
    with db.read_session() as session:
        row = session.scalars(select(KeyRow)).one()
        everything = " ".join(str(value) for value in vars(row).values())
    entry = registry.get(Security).audit.search(AuditFilter()).entries[0]
    assert (entry.action, entry.object_id) == ("api.key_made", made.info.id)
    for place in (everything, str(entry)):
        assert made.key not in place
        assert made.key[6:] not in place


def test_who_gets_in(workspace: Database) -> None:
    service = ApiService()
    good = service.make_key("Good", utc_now() + DAY)
    short = service.make_key("Short", utc_now() + timedelta(milliseconds=30))
    back = service.make_key("Back", utc_now() + DAY)
    service.take_back_key(back.info.id)

    assert service.let_in(good.key) == good.info
    with pytest.raises(KeyWrongError):
        service.let_in(good.key + "x")
    with pytest.raises(KeyWrongError):
        service.let_in("")
    with pytest.raises(KeyEndedError, match="“Back” was taken back"):
        service.let_in(back.key)
    while utc_now() < short.info.ends_at:
        pass
    with pytest.raises(KeyEndedError, match="“Short” has ended"):
        service.let_in(short.key)
    assert [service.works(it.info.id) for it in (good, short, back)] == [True, False, False]


def test_a_key_that_was_taken_back_stays_out_while_its_last_call_is_written_down(
    workspace: Database,
) -> None:
    service = ApiService()
    made = service.make_key("Night upload", utc_now() + DAY)
    before = service.let_in(made.key)
    service.take_back_key(made.info.id)
    service.remember_use(before)
    with pytest.raises(KeyEndedError):
        service.let_in(made.key)
    key = service.list_keys()[0]
    assert key.last_used_at is not None
    assert key.taken_back_at is not None


def test_many_refusals_are_one_entry_a_minute() -> None:
    now = 0.0
    refusals = Refusals(lambda: now)
    assert [refusals.count("api.key_wrong") for _ in range(4)] == [1, 0, 0, 0]
    assert refusals.count("api.key_missing") == 1
    now = TELL_EVERY
    assert refusals.count("api.key_wrong") == 4
    assert refusals.count("api.key_wrong") == 0
