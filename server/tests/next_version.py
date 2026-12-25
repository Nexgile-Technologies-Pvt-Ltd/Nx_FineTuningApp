"""Adds one step to the database of the installed engine, inside the image of `next.Dockerfile`."""

import sys

from nx_engine.core import db
from nx_engine.core.modules import enabled_modules

STEPS = {
    "works": "op.execute('CREATE TABLE hello_next (id INTEGER)')",
    # The first statement shows that nothing of a failed upgrade stays.
    "fails": "op.execute('CREATE TABLE hello_half (id INTEGER)'); op.execute('SELECT * FROM nowhere')",
}

[hello] = [module for module in enabled_modules() if module.name == "hello"]
assert hello.migrations
[newest] = db.newest_steps(hello)
(hello.migrations / "hello_9999_next.py").write_text(
    f"""from alembic import op

revision = "hello_9999"
down_revision = {newest!r}
branch_labels = None
depends_on = None


def upgrade() -> None:
    {STEPS[sys.argv[1]]}
"""
)
