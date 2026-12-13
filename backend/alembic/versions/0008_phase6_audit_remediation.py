"""Add Phase 6 audit remediation columns (grounding semantics, per-specialist provenance, structured findings)

Revision ID: 0008_phase6_audit_remediation
Revises: 0007_phase6_agent_execution
Create Date: 2026-12-12 03:22:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0008_phase6_audit_remediation"
down_revision: Union[str, None] = "0007_phase6_agent_execution"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "agent_runs",
        sa.Column("evidence_available", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(
        "agent_runs",
        sa.Column("grounding_status", sa.String(length=30), server_default="ungrounded", nullable=False),
    )
    op.add_column(
        "agent_runs",
        sa.Column("findings_json", sa.JSON(), nullable=True),
    )
    op.alter_column("agent_runs", "grounded", server_default="false")

    # Conservative backfill for any legacy 0007 agent_runs records
    op.execute(
        """
        UPDATE agent_runs
        SET
            evidence_available = CASE
                WHEN abstained = true THEN false
                WHEN EXISTS (
                    SELECT 1 FROM agent_source_references r
                    WHERE r.run_id = agent_runs.id AND r.included_in_prompt = true
                ) THEN true
                ELSE false
            END,
            grounding_status = CASE
                WHEN abstained = true THEN 'abstained'
                WHEN status IN ('failed', 'timed_out', 'cancelled') THEN 'ungrounded'
                WHEN EXISTS (
                    SELECT 1 FROM agent_source_references r
                    WHERE r.run_id = agent_runs.id AND r.cited_in_answer = true
                ) THEN 'partially_grounded'
                WHEN EXISTS (
                    SELECT 1 FROM agent_source_references r
                    WHERE r.run_id = agent_runs.id AND r.included_in_prompt = true
                ) THEN 'evidence_only'
                ELSE 'ungrounded'
            END
        """
    )

    op.add_column(
        "agent_source_references",
        sa.Column("agent_name", sa.String(length=50), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("agent_source_references", "agent_name")
    op.alter_column("agent_runs", "grounded", server_default="true")
    op.drop_column("agent_runs", "findings_json")
    op.drop_column("agent_runs", "grounding_status")
    op.drop_column("agent_runs", "evidence_available")
