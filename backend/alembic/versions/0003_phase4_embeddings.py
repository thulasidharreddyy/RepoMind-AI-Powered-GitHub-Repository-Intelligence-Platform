"""Add Phase 4 embedding & vector-store tracking columns

Revision ID: 0003_phase4_embeddings
Revises: 0002_phase3_code_intel
Create Date: 2026-11-26 02:11:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0003_phase4_embeddings"
down_revision: Union[str, None] = "0002_phase3_code_intel"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Repositories: track Phase 4 embedding progress separately from Phase 2/3 ingestion status
    op.add_column(
        "repositories",
        sa.Column("embedding_status", sa.String(length=50), server_default="pending", nullable=False),
    )
    op.add_column(
        "repositories",
        sa.Column("embedding_status_message", sa.Text(), nullable=True),
    )
    op.add_column(
        "repositories",
        sa.Column("embedded_units_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "repositories",
        sa.Column("last_embedded_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Code units: incremental hash/model state for reliable PG <-> ChromaDB sync & recovery
    op.add_column(
        "code_units",
        sa.Column("embedding_status", sa.String(length=30), server_default="pending", nullable=False),
    )
    op.add_column(
        "code_units",
        sa.Column("embedded_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "code_units",
        sa.Column("embedded_model", sa.String(length=150), nullable=True),
    )
    op.add_column(
        "code_units",
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "code_units",
        sa.Column("embedding_error", sa.Text(), nullable=True),
    )

    op.create_index("ix_code_units_embedding_status", "code_units", ["embedding_status"], unique=False)
    op.create_index("ix_code_units_embedded_hash", "code_units", ["embedded_hash"], unique=False)
    op.create_index(
        "ix_code_units_repo_embed_status",
        "code_units",
        ["repository_id", "embedding_status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_code_units_repo_embed_status", table_name="code_units")
    op.drop_index("ix_code_units_embedded_hash", table_name="code_units")
    op.drop_index("ix_code_units_embedding_status", table_name="code_units")

    op.drop_column("code_units", "embedding_error")
    op.drop_column("code_units", "embedded_at")
    op.drop_column("code_units", "embedded_model")
    op.drop_column("code_units", "embedded_hash")
    op.drop_column("code_units", "embedding_status")

    op.drop_column("repositories", "last_embedded_at")
    op.drop_column("repositories", "embedded_units_count")
    op.drop_column("repositories", "embedding_status_message")
    op.drop_column("repositories", "embedding_status")
