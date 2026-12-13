"""Add durable deletion_requested_at column for recoverable ChromaDB cleanup

Revision ID: 0004_phase4_deletion_recovery
Revises: 0003_phase4_embeddings
Create Date: 2026-11-26 02:46:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0004_phase4_deletion_recovery"
down_revision: Union[str, None] = "0003_phase4_embeddings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "repositories",
        sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_repositories_deletion_requested_at",
        "repositories",
        ["deletion_requested_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_repositories_deletion_requested_at", table_name="repositories")
    op.drop_column("repositories", "deletion_requested_at")
