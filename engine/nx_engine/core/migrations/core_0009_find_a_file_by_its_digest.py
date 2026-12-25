"""Find a file by its digest

Since core_0008 the key of a file begins with its project. Whoever asks for a digest without a project made the
database read all files, and each document that comes in asks several times.

Revision: core_0009
After: core_0008
"""

from alembic import op

revision = "core_0009"
down_revision = "core_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_core_files_digest", "core_files", ["digest"])


def downgrade() -> None:
    op.drop_index("ix_core_files_digest", table_name="core_files")
