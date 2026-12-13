"""Persist source reference prompt inclusion provenance

Revision ID: 0006_phase5_1_provenance
Revises: 0005_phase5_rag_conversations
Create Date: 2026-12-07 20:45:00.000000

Adds nullable `included_in_prompt` boolean column to `source_references`:
  - Newly persisted Phase 5.1+ turns store explicit `True` (included in `<code_context>`)
    or `False` (retrieved but excluded by prompt budget).
  - Conservative legacy backfill sets `True` ONLY when `messages.retrieved_chunks_count = 1`
    (mathematical proof that the sole retrieved chunk had to enter the prompt, since
    empty `included_chunks` aborted prior to `_persist_turn`).
  - Legacy multi-chunk turns (`retrieved_chunks_count != 1`) remain `NULL`
    (explicitly representing unknown pre-5.1 prompt inclusion without guessing).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0006_phase5_1_provenance"
down_revision: Union[str, None] = "0005_phase5_rag_conversations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "source_references",
        sa.Column("included_in_prompt", sa.Boolean(), nullable=True),
    )
    op.execute(
        """
        UPDATE source_references AS sr
        SET included_in_prompt = TRUE
        FROM messages AS m
        WHERE sr.message_id = m.id
          AND m.role = 'assistant'
          AND m.retrieved_chunks_count = 1
        """
    )


def downgrade() -> None:
    op.drop_column("source_references", "included_in_prompt")
