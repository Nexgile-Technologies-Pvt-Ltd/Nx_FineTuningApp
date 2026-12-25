"""The activity log (#187): the suite of the contract, and every way to damage the log."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    AuditCategory,
    AuditDetailsError,
    AuditFilter,
    AuditResult,
    AuditUnavailableError,
)
from nx_engine.core.db import Database, alembic_config
from nx_engine.core.modules import read_module
from nx_engine.modules.security.audit import service as audit_module
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.tests.contract_suite import AuditSuite


@pytest.fixture
def audit(sessions: Database) -> AuditService:
    return AuditService(sessions)


@pytest.fixture
def damage(workspace_file: Path, sessions: Database) -> Callable[..., None]:
    """Change the file from outside, as somebody who knows what they do would."""

    def change(*statements: str) -> None:
        with closing(sqlite3.connect(workspace_file)) as connection, connection:
            for action in ("update", "delete"):
                connection.execute(f"DROP TRIGGER IF EXISTS security_audit_entries_no_{action}")
            for statement in statements:
                connection.execute(statement)

    return change


class TestAudit(AuditSuite):
    @pytest.fixture
    def break_log(self, damage: Callable[..., None]) -> Callable[[], None]:
        return lambda: damage(
            "CREATE TRIGGER full BEFORE INSERT ON security_audit_entries"
            " BEGIN SELECT RAISE(ABORT, 'the disk is full'); END"
        )


def fill(audit: AuditService, count: int = 10) -> None:
    for number in range(1, count + 1):
        audit.record("projects.renamed", "project", f"p-{number}", {"note": f"Größe {number}"})


# -- the past cannot change without being seen -------------------------------------------- #

COPY = (
    "id, at, actor_kind, actor_name, action, category, object_type, object_id, project_id, "
    "result, details, previous_digest, digest"
)


@pytest.mark.parametrize(
    ("what", "statements", "first_damaged"),
    [
        ("text changed", ["UPDATE security_audit_entries SET details = '{}' WHERE number = 4"], 4),
        ("time", ["UPDATE security_audit_entries SET at = '2020-01-01' WHERE number = 1"], 1),
        ("actor", ["UPDATE security_audit_entries SET actor_name = 'Eve' WHERE number = 10"], 10),
        ("result", ["UPDATE security_audit_entries SET result = 'failed' WHERE number = 7"], 7),
        ("first deleted", ["DELETE FROM security_audit_entries WHERE number = 1"], 1),
        ("middle deleted", ["DELETE FROM security_audit_entries WHERE number = 5"], 5),
        ("last deleted", ["DELETE FROM security_audit_entries WHERE number = 10"], 10),
        ("end deleted", ["DELETE FROM security_audit_entries WHERE number > 6"], 7),
        ("everything deleted", ["DELETE FROM security_audit_entries"], 1),
        (
            "two entries changed places",
            [
                "UPDATE security_audit_entries SET number = 99 WHERE number = 3",
                "UPDATE security_audit_entries SET number = 3 WHERE number = 4",
                "UPDATE security_audit_entries SET number = 4 WHERE number = 99",
            ],
            3,
        ),
        (
            "deleted, and the numbers closed up",
            [
                "DELETE FROM security_audit_entries WHERE number = 5",
                "UPDATE security_audit_entries SET number = number - 1 WHERE number > 5",
            ],
            5,
        ),
        (
            "an entry copied to the end",
            [
                f"INSERT INTO security_audit_entries (number, {COPY})"
                " SELECT 11, 'other-id', at, actor_kind, actor_name, action, category,"
                " object_type, object_id, project_id, result, details, previous_digest, digest"
                " FROM security_audit_entries WHERE number = 10"
            ],
            11,
        ),
        ("the note of the end deleted", ["DELETE FROM security_audit_head"], 11),
        ("the note of the end changed", ["UPDATE security_audit_head SET number = 8"], 9),
    ],
)
def test_the_check_names_the_first_damaged_place(
    audit: AuditService,
    damage: Callable[..., None],
    what: str,
    statements: list[str],
    first_damaged: int,
) -> None:
    fill(audit)
    assert audit.verify().intact
    damage(*statements)
    check = audit.verify()
    assert not check.intact, what
    assert check.first_damaged == first_damaged, what
    assert check.reason


def test_a_new_digest_moves_the_damage_to_the_next_entry(
    audit: AuditService, damage: Callable[..., None]
) -> None:
    """Somebody changes entry 4 and also its digest. Then entry 5 does not fit any more."""
    fill(audit)
    entry = audit.search(AuditFilter(object_id="p-4")).entries[0]
    row = {
        "id": entry.id, "at": entry.at, "actor_kind": "user", "actor_name": "Eve", "actor_id": None,
        "action": entry.action, "category": "change", "object_type": "project",
        "object_id": "p-4", "project_id": None, "result": "succeeded",
        "details": '{"note":"Größe 4"}',
    }  # fmt: skip
    digest = audit_module.digest_of(row, 4, entry.previous_digest)
    damage(
        f"UPDATE security_audit_entries SET actor_name = 'Eve', digest = '{digest}' WHERE number = 4"
    )
    assert audit.verify().first_damaged == 5


def test_the_app_itself_cannot_change_an_entry(audit: AuditService, sessions: Database) -> None:
    fill(audit, 2)
    for statement in (
        "UPDATE security_audit_entries SET result = 'failed'",
        "DELETE FROM security_audit_entries",
    ):
        with pytest.raises(sa.exc.IntegrityError), sessions.session() as session:
            session.execute(sa.text(statement))
    assert audit.verify().intact


def test_a_whole_new_log_is_only_noticed_with_an_exported_digest(
    audit: AuditService, damage: Callable[..., None]
) -> None:
    """What the log cannot do by itself. The documents say so."""
    fill(audit)
    exported = audit.head()
    damage(
        "DELETE FROM security_audit_entries",
        f"UPDATE security_audit_head SET number = 0, digest = '{'0' * 64}'",
    )
    fill(audit)
    assert audit.verify().intact
    check = audit.verify(exported)
    assert not check.intact
    assert check.first_damaged == 10


# -- order ------------------------------------------------------------------------------------- #


def test_the_order_comes_from_the_counter(
    audit: AuditService, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 3, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(audit_module, "utc_now", lambda: now)
    audit.record("projects.created", "project", "first")
    now -= timedelta(days=400)  # the clock is set back
    audit.record("projects.created", "project", "second")
    newest = audit.search().entries
    assert [entry.object_id for entry in newest] == ["second", "first"]
    assert newest[0].at < newest[1].at
    assert audit.verify().intact


def test_many_events_at_once_stay_in_order(audit: AuditService, sessions: Database) -> None:
    def work(name: int) -> None:
        for number in range(50):
            if number % 2:
                audit.record("projects.renamed", "project", f"{name}/{number}")
            else:
                with sessions.session() as session:
                    audit.record("projects.renamed", "project", f"{name}/{number}", session=session)

    threads = [threading.Thread(target=work, args=(name,)) for name in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    entries = list(audit.all())
    assert [entry.number for entry in entries] == list(range(1, 401))
    for name in range(8):
        own = [e.object_id for e in entries if e.object_id.startswith(f"{name}/")]
        assert own == [f"{name}/{number}" for number in range(50)]
    assert audit.verify().intact


# -- the entry and the change belong together --------------------------------------------------- #


def test_an_entry_goes_with_the_change(audit: AuditService, sessions: Database) -> None:
    def change(*, fails: bool) -> None:
        with sessions.session() as session:
            session.execute(
                sa.text("INSERT INTO security_settings (name, value) VALUES ('x', 'y')")
            )
            audit.record("projects.created", "project", "p", session=session)
            if fails:
                raise OSError("something else went wrong")

    with pytest.raises(OSError, match="something else"):
        change(fails=True)
    assert audit.head() is None
    change(fails=False)
    assert audit.verify().checked == 1


def test_without_an_entry_there_is_no_change(
    audit: AuditService, sessions: Database, damage: Callable[..., None]
) -> None:
    fill(audit, 1)
    damage("DROP TABLE security_audit_head")
    with pytest.raises(AuditUnavailableError), sessions.session() as session:
        session.execute(sa.text("INSERT INTO security_settings (name, value) VALUES ('x', 'y')"))
        audit.record("projects.created", "project", "p", session=session)
    with sessions.read_session() as session:
        assert session.execute(sa.text("SELECT count(*) FROM security_settings")).scalar() == 0
    assert audit.search().entries  # reading goes on


def test_missed_reads_are_noted_when_the_log_works_again(
    audit: AuditService, damage: Callable[..., None]
) -> None:
    damage("ALTER TABLE security_audit_head RENAME TO away")
    before = datetime.now(UTC)
    for _ in range(3):
        audit.record_read("document", "d")
    damage("ALTER TABLE away RENAME TO security_audit_head")
    audit.record_read("document", "d")
    read, missed = audit.search().entries
    assert read.action == "data.read"
    assert missed.action == "security.reads_not_recorded"
    assert missed.category is AuditCategory.SYSTEM
    assert missed.result is AuditResult.FAILED
    assert missed.details["count"] == 3
    since = missed.details["since"]
    assert isinstance(since, str)
    assert datetime.fromisoformat(since) >= before
    audit.record_read("document", "d")
    assert audit.search().entries[0].number == 3  # and only once


def test_an_object_is_an_id_and_not_a_text(audit: AuditService) -> None:
    for object_id in ("x" * 301, "two\nlines"):
        with pytest.raises(AuditDetailsError):
            audit.record("projects.created", "project", object_id)


# -- speed ----------------------------------------------------------------------------------------- #


def test_the_log_does_not_slow_down_the_work(audit: AuditService, sessions: Database) -> None:
    """A generous limit, so that a busy computer does not fail it. docs/decisions/E20.3.md has
    the measured numbers."""
    started = time.perf_counter()
    with sessions.session() as session:
        for number in range(2000):
            audit.record("projects.renamed", "project", str(number), session=session)
    assert time.perf_counter() - started < 20
    started = time.perf_counter()
    assert audit.verify().checked == 2000
    assert time.perf_counter() - started < 10


def test_an_export_reads_everything_in_steps(
    audit: AuditService, sessions: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_module, "_BATCH", 7)
    with sessions.session() as session:
        for number in range(21):
            audit.record("projects.renamed", "project", str(number), session=session)
    assert [entry.object_id for entry in audit.all()] == [str(number) for number in range(21)]
    wanted: Iterator[object] = audit.all(AuditFilter(object_id="20"))
    assert len(list(wanted)) == 1


def test_the_log_from_before_the_login_stays_whole(tmp_path: Path) -> None:
    """The column for the ID of a person came later. The old entries keep their digests, and the
    triggers still protect them."""
    module = read_module(Path(__file__).resolve().parents[1])
    database = Database(tmp_path / "old.db")
    with database.engine.begin() as connection:
        config = alembic_config(module, connection)
        command.upgrade(config, "security_0001")
        row = {
            "id": "e-1", "at": datetime(2026, 12, 25, tzinfo=UTC), "actor_kind": "user",
            "actor_name": "Local user", "actor_id": None, "action": "projects.created",
            "category": "change", "object_type": "project", "object_id": "p", "project_id": None,
            "result": "succeeded", "details": "{}",
        }  # fmt: skip
        digest = audit_module.digest_of(row, 1, audit_module.FIRST_PREVIOUS)
        del row["actor_id"]
        row |= {
            "at": "2026-12-25 00:00:00.000000", "number": 1, "digest": digest,
            "previous_digest": audit_module.FIRST_PREVIOUS,
        }  # fmt: skip
        old = sa.table("security_audit_entries", *map(sa.column, row))
        connection.execute(old.insert().values(row))
        connection.execute(
            sa.text("UPDATE security_audit_head SET number = 1, digest = :it").bindparams(it=digest)
        )
    database.migrate([module])
    audit = AuditService(database, lambda: Actor(kind=ActorKind.USER, name="Ana", id="person-1"))
    assert audit.record("projects.renamed", "project", "p").actor.id == "person-1"
    assert audit.verify().intact
    assert [it.actor.id for it in audit.search().entries] == ["person-1", ""]
    for change in ("actor_id = NULL", "actor_id = 'person-2'", "actor_name = 'Eve'"):
        with pytest.raises(sa.exc.DBAPIError), database.session() as session:
            session.execute(sa.text(f"UPDATE security_audit_entries SET {change}"))
    with database.session() as session:
        session.execute(sa.text("DROP TRIGGER security_audit_entries_no_update"))
        session.execute(sa.text("UPDATE security_audit_entries SET actor_id = NULL"))
    assert audit.verify().first_damaged == 2
    database.close()
