"""Create Phase 7 multi-repository comparison tables with ON DELETE SET NULL retention

Revision ID: 0010_phase7_multi_repo_comparison
Revises: 0009_phase6_final_remediation
Create Date: 2026-12-15 02:20:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0010_phase7_comparison"
down_revision: Union[str, None] = "0009_phase6_final_remediation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "comparisons",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "repository_a_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "repository_b_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("repository_a_full_name", sa.String(length=200), nullable=False),
        sa.Column("repository_b_full_name", sa.String(length=200), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("focus_areas_json", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column(
            "evidence_available",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "grounded",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "grounding_status",
            sa.String(length=30),
            nullable=False,
            server_default=sa.text("'ungrounded'"),
        ),
        sa.Column(
            "abstained",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("repo_a_metrics_json", sa.JSON(), nullable=True),
        sa.Column("repo_b_metrics_json", sa.JSON(), nullable=True),
        sa.Column("comparison_result_json", sa.JSON(), nullable=True),
        sa.Column("summary_markdown", sa.Text(), nullable=True),
        sa.Column("rejected_citations_json", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("model_name", sa.String(length=150), nullable=True),
        sa.Column("embedding_model", sa.String(length=150), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "repository_a_id IS NULL OR repository_b_id IS NULL OR repository_a_id <> repository_b_id",
            name="ck_comparisons_distinct_repos",
        ),
        sa.CheckConstraint(
            "(NOT grounded) OR (grounding_status = 'grounded' AND NOT abstained AND evidence_available)",
            name="ck_comparisons_grounding_invariant",
        ),
    )
    op.create_index("ix_comparisons_repository_a_id", "comparisons", ["repository_a_id"])
    op.create_index("ix_comparisons_repository_b_id", "comparisons", ["repository_b_id"])
    op.create_index("ix_comparisons_status", "comparisons", ["status"])
    op.create_index("ix_comparisons_created_at", "comparisons", ["created_at"])

    op.create_table(
        "comparison_source_references",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "comparison_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("comparisons.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "repository_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("repositories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "code_unit_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("code_units.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("repository_side", sa.String(length=1), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("language", sa.String(length=50), nullable=True),
        sa.Column("unit_type", sa.String(length=50), nullable=True),
        sa.Column("symbol_name", sa.String(length=1000), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column("included_in_prompt", sa.Boolean(), nullable=True),
        sa.Column(
            "cited_in_answer",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "repository_side IN ('A', 'B')",
            name="ck_comparison_source_refs_side",
        ),
    )
    op.create_index(
        "ix_comparison_source_references_comparison_id",
        "comparison_source_references",
        ["comparison_id"],
    )
    op.create_index(
        "ix_comparison_source_references_repository_id",
        "comparison_source_references",
        ["repository_id"],
    )
    op.create_index(
        "ix_comparison_source_references_code_unit_id",
        "comparison_source_references",
        ["code_unit_id"],
    )
    op.create_index(
        "ix_comparison_source_refs_comp_side_rank",
        "comparison_source_references",
        ["comparison_id", "repository_side", "rank"],
    )


def downgrade() -> None:
    op.drop_index("ix_comparison_source_refs_comp_side_rank", table_name="comparison_source_references")
    op.drop_index("ix_comparison_source_references_code_unit_id", table_name="comparison_source_references")
    op.drop_index("ix_comparison_source_references_repository_id", table_name="comparison_source_references")
    op.drop_index("ix_comparison_source_references_comparison_id", table_name="comparison_source_references")
    op.drop_table("comparison_source_references")

    op.drop_index("ix_comparisons_created_at", table_name="comparisons")
    op.drop_index("ix_comparisons_status", table_name="comparisons")
    op.drop_index("ix_comparisons_repository_b_id", table_name="comparisons")
    op.drop_index("ix_comparisons_repository_a_id", table_name="comparisons")
    op.drop_table("comparisons")
