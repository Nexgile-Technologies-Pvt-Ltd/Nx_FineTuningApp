"""Alembic runs this for one module at a time. See `nx_engine.core.db.alembic_config`."""

import importlib
from typing import Any, Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from nx_engine.core.db import UtcDateTime

config = context.config
module = config.attributes["module"]
connection = config.attributes["connection"]
metadata = importlib.import_module(f"{module.package}.models").Base.metadata


def render(kind: str, item: Any, autogen: AutogenContext) -> str | Literal[False]:
    """Write our own column type the way a person would."""
    if kind == "type" and isinstance(item, UtcDateTime):
        autogen.imports.add("from nx_engine.core.db import UtcDateTime")
        return "UtcDateTime()"
    return False


def ended(ctx: Any, step: Any, heads: Any, run_args: Any) -> None:
    """Tell `steps.py` that a step has ended."""
    if tell := config.attributes.get("on_step"):
        tell(module.name, step.up_revision_id)


context.configure(
    connection=connection,
    target_metadata=metadata,
    version_table=f"alembic_version_{module.name}",
    # SQLite cannot change most things about a column. Batch mode copies the table instead.
    render_as_batch=True,
    render_item=render,
    transaction_per_migration=False,
    on_version_apply=ended,
    include_name=lambda name, kind, _parents: (
        kind != "table" or (name or "").startswith(f"{module.name}_")
    ),
)
with context.begin_transaction():
    context.run_migrations()
