"""Which steps of a migration the version before can live with (E02.5)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from nx_engine.core import db, modules, server
from nx_engine.core.modules import CORE, ModuleInfo, all_modules
from nx_engine.core.settings import Settings

NEW = "op.create_table('hello_new', sa.Column('id', sa.Integer, primary_key=True))"
FINE = {
    "a table with an index": f"{NEW}; op.create_index('hello_new_id', 'hello_new', ['id'], unique=True)",
    "a rule for a new table": f"{NEW}; op.create_check_constraint('hello_new_big', 'hello_new', 'id > 5')",
    "a column that may be empty": "op.add_column('hello_greetings', sa.Column('mood', sa.Text))",
    "a column with a default, filled": (
        "op.add_column('hello_greetings', sa.Column('mood', sa.Text, nullable=False, server_default='x'));"
        "op.execute(\"UPDATE hello_greetings SET mood = name WHERE name <> ''\")"
    ),
    "a column that leads to another table": (
        f"{NEW}; op.add_column('hello_greetings', sa.Column('new_id', sa.Integer));"
        "op.create_foreign_key('hello_fk', 'hello_greetings', 'hello_new', ['new_id'], ['id'])"
    ),
    "an index": "op.create_index('hello_name', 'hello_greetings', ['name'])",
}
BREAKS = {
    "a column that nobody fills": "op.add_column('hello_greetings', sa.Column('mood', sa.Text, nullable=False))",
    "a column that is gone": "op.drop_column('hello_greetings', 'name')",
    "a column with another name": "op.alter_column('hello_greetings', 'name', new_column_name='who')",
    "a table that is gone": "op.drop_table('hello_greetings')",
    "a new rule for old rows": "op.create_check_constraint('hello_long', 'hello_greetings', 'length(name) > 0')",
    "no two rows with the same name": (
        "op.create_index('hello_one', 'hello_greetings', ['name'], unique=True)"
    ),
    "other content": 'op.execute("UPDATE hello_greetings SET name = upper(name)")',
}


@pytest.fixture
def next_version(
    server_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], Settings]:
    """Upgrade the database with a version that has one more step, and come back to this version."""
    server.migrate(server_settings, _enabled(server_settings))

    def upgrade(step: str) -> Settings:
        [hello] = [module for module in all_modules() if module.name == "hello"]
        [newest] = db.newest_steps(hello)
        folder = tmp_path / "hello"
        folder.mkdir()
        for file in hello.migrations.glob("*.py"):
            (folder / file.name).write_bytes(file.read_bytes())
        (folder / "hello_9999_next.py").write_text(
            "import sqlalchemy as sa\nfrom alembic import op\n"
            f"revision, down_revision = 'hello_9999', {newest!r}\nbranch_labels = depends_on = None\n"
            f"def upgrade() -> None:\n    {step}\n",
            encoding="utf-8",
        )
        with monkeypatch.context() as patch:
            its = property(lambda it: folder if it.name == "hello" else it.path / "migrations")
            patch.setattr(ModuleInfo, "migrations", its)
            server.migrate(server_settings, _enabled(server_settings))
        return server_settings

    return upgrade


def _enabled(settings: Settings) -> list[ModuleInfo]:
    return list(modules.enabled_modules(settings.enable_modules, settings.disable_modules))


@pytest.mark.parametrize("name", FINE)
def test_the_version_before_goes_on_after_a_step_that_adds(
    name: str, next_version: Callable[[str], Settings]
) -> None:
    settings = next_version(FINE[name])
    opened, _, lock = server.open_server(settings, _enabled(settings))
    with opened.database.session() as session:
        session.execute(
            sa.text(
                "INSERT INTO hello_greetings (id, name, message, created_at) VALUES ('1', 'Zoë', '', now())"
            )
        )
    opened.database.close()
    lock.release()
    # The newer version comes back, and has nothing to do.
    server.migrate(settings, _enabled(settings))


@pytest.mark.parametrize("name", BREAKS)
def test_the_version_before_says_why_it_cannot_go_on(
    name: str, next_version: Callable[[str], Settings]
) -> None:
    settings = next_version(BREAKS[name])
    with pytest.raises(db.ServerTooNewError, match="hello_greetings") as error:
        server.open_server(settings, _enabled(settings))
    assert "restore the last backup" in str(error.value.next_step)


def test_a_newer_version_that_noted_nothing_is_refused(
    next_version: Callable[[str], Settings],
) -> None:
    settings = next_version(FINE["an index"])
    assert settings.server
    database = server.open_database(settings.server)
    with database.engine.begin() as connection:
        connection.execute(sa.text("DELETE FROM core_steps WHERE revision = 'hello_9999'"))
    database.close()
    with pytest.raises(db.ServerTooNewError, match="did not say what it changed"):
        server.open_server(settings, _enabled(settings))


RELEASES = Path(__file__).parents[1] / "releases.json"


def test_the_last_release_can_live_with_every_step_since_then(empty_postgres: str) -> None:
    """`uv run nx mark-release` fills the file. A step that has to break it says why, see docs/support-policy.md."""
    releases = json.loads(RELEASES.read_text(encoding="utf-8"))
    if not releases:
        return  # Nobody has an older version yet.
    released = list(releases.values())[-1]
    database = db.Database(sa.make_url(empty_postgres))
    with database.engine.begin() as connection:
        database.migrate_together(all_modules(), connection)
        breaks: dict[str, str] = dict(
            connection.execute(sa.text("SELECT revision, breaks FROM core_steps")).all()
        )
    database.close()
    problems = []
    for module in (CORE, *all_modules()):
        if not any(module.migrations.glob("*.py")):
            continue
        scripts = ScriptDirectory.from_config(db.alembic_config(module))
        base = released.get(module.name, "base")
        for script in scripts.iterate_revisions("heads", base):
            if breaks[script.revision] and not hasattr(script.module, "BREAKS_THE_LAST_RELEASE"):
                problems.append(f"{script.revision}: {breaks[script.revision]}")
    assert problems == [], "take it away one release later, see docs/support-policy.md"
