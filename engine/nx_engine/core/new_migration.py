"""Writes the next migration of a module. Developers call it through `uv run nx migration`."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from alembic import command
from alembic.script import ScriptDirectory

from .db import Database, alembic_config
from .modules import CORE, all_modules


def main(name: str, message: str) -> int:
    """Upgrade an empty database, compare it with the module's models, and write the difference."""
    module = next(module for module in (CORE, *all_modules()) if module.name == name)
    module.migrations.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", message.lower()).strip("_")[:40]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        database = Database(Path(folder) / "empty.db")
        database.migrate([module])
        with database.engine.connect() as connection:
            config = alembic_config(module, connection)
            config.set_main_option("file_template", "%%(rev)s_%%(slug)s")
            config.set_main_option("revision_environment", "true")
            count = len(list(ScriptDirectory.from_config(config).walk_revisions()))
            script = command.revision(
                config,
                message=slug,
                rev_id=f"{name}_{count + 1:04d}",
                autogenerate=True,
                version_path=str(module.migrations),
            )
        database.close()
    path = getattr(script, "path", None)
    for step in (["format"], ["check", "--fix"]):
        subprocess.run([sys.executable, "-m", "ruff", *step, "--quiet", str(path)], check=False)
    sys.stdout.write(
        f"Wrote {path}\nRead it before you push: Alembic does not see every change, such as a renamed column.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
