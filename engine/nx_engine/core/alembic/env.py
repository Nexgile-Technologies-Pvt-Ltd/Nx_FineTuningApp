"""Alembic runs this for one module at a time. See `nx_engine.core.db.alembic_config`."""

import importlib

from alembic import context

config = context.config
module = config.attributes["module"]
connection = config.attributes["connection"]
metadata = importlib.import_module(f"{module.package}.models").Base.metadata

context.configure(
    connection=connection,
    target_metadata=metadata,
    version_table=f"alembic_version_{module.name}",
    # SQLite cannot change most things about a column. Batch mode copies the table instead.
    render_as_batch=True,
    transaction_per_migration=False,
    include_name=lambda name, kind, _parents: (
        kind != "table" or (name or "").startswith(f"{module.name}_")
    ),
)
with context.begin_transaction():
    context.run_migrations()
