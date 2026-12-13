"""Add Phase 6 LangGraph agent execution history tables

Revision ID: 0007_phase6_agent_execution
Revises: 0006_phase5_1_provenance
Create Date: 2026-12-12 01:41:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0007_phase6_agent_execution"
down_revision: Union[str, None] = "0006_phase5_1_provenance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("repository_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("requested_agent", sa.String(length=50), nullable=True),
        sa.Column("routed_agent", sa.String(length=50), nullable=False),
        sa.Column("routing_reason", sa.Text(), nullable=True),
        sa.Column("used_rag_bypass", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("grounded", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("abstained", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("final_answer", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("steps_executed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tool_calls_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("model_name", sa.String(length=150), nullable=True),
        sa.Column("total_latency_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("rejected_citations_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_runs_conversation_id", "agent_runs", ["conversation_id"], unique=False)
    op.create_index("ix_agent_runs_repository_id", "agent_runs", ["repository_id"], unique=False)
    op.create_index("ix_agent_runs_repo_created", "agent_runs", ["repository_id", "created_at"], unique=False)
    op.create_index("ix_agent_runs_routed_agent", "agent_runs", ["routed_agent"], unique=False)
    op.create_index("ix_agent_runs_status", "agent_runs", ["status"], unique=False)

    op.create_table(
        "agent_step_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("node_name", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=50), nullable=True),
        sa.Column("tool_name", sa.String(length=80), nullable=True),
        sa.Column("tool_args_json", sa.JSON(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_step_logs_run_id", "agent_step_logs", ["run_id"], unique=False)
    op.create_index("ix_agent_step_logs_run_idx", "agent_step_logs", ["run_id", "step_index"], unique=False)

    op.create_table(
        "agent_source_references",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("repository_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("code_unit_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("language", sa.String(length=50), nullable=True),
        sa.Column("unit_type", sa.String(length=50), nullable=True),
        sa.Column("symbol_name", sa.String(length=1000), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=False),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column("cited_in_answer", sa.Boolean(), nullable=False),
        sa.Column("included_in_prompt", sa.Boolean(), nullable=True),
        sa.Column("source_tool", sa.String(length=50), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["code_unit_id"], ["code_units.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_source_references_code_unit_id", "agent_source_references", ["code_unit_id"], unique=False)
    op.create_index("ix_agent_source_references_repository_id", "agent_source_references", ["repository_id"], unique=False)
    op.create_index("ix_agent_source_references_run_id", "agent_source_references", ["run_id"], unique=False)
    op.create_index("ix_agent_source_refs_run_rank", "agent_source_references", ["run_id", "rank"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_agent_source_refs_run_rank", table_name="agent_source_references")
    op.drop_index("ix_agent_source_references_run_id", table_name="agent_source_references")
    op.drop_index("ix_agent_source_references_repository_id", table_name="agent_source_references")
    op.drop_index("ix_agent_source_references_code_unit_id", table_name="agent_source_references")
    op.drop_table("agent_source_references")

    op.drop_index("ix_agent_step_logs_run_idx", table_name="agent_step_logs")
    op.drop_index("ix_agent_step_logs_run_id", table_name="agent_step_logs")
    op.drop_table("agent_step_logs")

    op.drop_index("ix_agent_runs_status", table_name="agent_runs")
    op.drop_index("ix_agent_runs_routed_agent", table_name="agent_runs")
    op.drop_index("ix_agent_runs_repo_created", table_name="agent_runs")
    op.drop_index("ix_agent_runs_repository_id", table_name="agent_runs")
    op.drop_index("ix_agent_runs_conversation_id", table_name="agent_runs")
    op.drop_table("agent_runs")
