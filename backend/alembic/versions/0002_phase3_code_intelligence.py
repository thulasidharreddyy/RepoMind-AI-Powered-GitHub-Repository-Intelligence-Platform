"""Add Phase 3 code intelligence schema (code_units & file hash tracking)

Revision ID: 0002_phase3_code_intel
Revises: 0001_initial_repos
Create Date: 2026-11-26 00:36:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0002_phase3_code_intel"
down_revision: Union[str, None] = "0001_initial_repos"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dup_count = (
        bind.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM (
                    SELECT repository_id, path
                    FROM repository_files
                    GROUP BY repository_id, path
                    HAVING COUNT(*) > 1
                ) AS duplicate_paths
                """
            )
        ).scalar()
        or 0
    )
    if dup_count > 0:
        raise RuntimeError(
            f"Migration aborted safely before creating unique constraint: detected {dup_count} "
            "duplicate (repository_id, path) group(s) in repository_files. Resolve duplicates before upgrading."
        )

    # Extend repository_files with incremental hash & parse tracking columns
    op.add_column("repository_files", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("repository_files", sa.Column("language", sa.String(length=50), nullable=True))
    op.add_column(
        "repository_files",
        sa.Column("parse_status", sa.String(length=50), server_default="pending", nullable=False),
    )
    op.add_column("repository_files", sa.Column("parse_error", sa.Text(), nullable=True))
    op.add_column("repository_files", sa.Column("parsed_at", sa.DateTime(timezone=True), nullable=True))

    op.create_index("ix_repository_files_content_hash", "repository_files", ["content_hash"], unique=False)
    op.create_index("ix_repository_files_language", "repository_files", ["language"], unique=False)
    op.create_unique_constraint("uq_repository_files_repo_path", "repository_files", ["repository_id", "path"])

    # Create code_units table
    op.create_table(
        "code_units",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("repository_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("file_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("language", sa.String(length=50), nullable=False),
        sa.Column("unit_type", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=True),
        sa.Column("qualified_name", sa.String(length=1000), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("docstring", sa.Text(), nullable=True),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["file_id"], ["repository_files.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_code_units_file_hash", "code_units", ["file_hash"], unique=False)
    op.create_index("ix_code_units_file_id", "code_units", ["file_id"], unique=False)
    op.create_index("ix_code_units_file_path", "code_units", ["file_path"], unique=False)
    op.create_index("ix_code_units_file_type", "code_units", ["file_id", "unit_type"], unique=False)
    op.create_index("ix_code_units_language", "code_units", ["language"], unique=False)
    op.create_index("ix_code_units_name", "code_units", ["name"], unique=False)
    op.create_index("ix_code_units_repo_file", "code_units", ["repository_id", "file_path"], unique=False)
    op.create_index("ix_code_units_repository_id", "code_units", ["repository_id"], unique=False)
    op.create_index("ix_code_units_unit_type", "code_units", ["unit_type"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_code_units_unit_type", table_name="code_units")
    op.drop_index("ix_code_units_repository_id", table_name="code_units")
    op.drop_index("ix_code_units_repo_file", table_name="code_units")
    op.drop_index("ix_code_units_name", table_name="code_units")
    op.drop_index("ix_code_units_language", table_name="code_units")
    op.drop_index("ix_code_units_file_type", table_name="code_units")
    op.drop_index("ix_code_units_file_path", table_name="code_units")
    op.drop_index("ix_code_units_file_id", table_name="code_units")
    op.drop_index("ix_code_units_file_hash", table_name="code_units")
    op.drop_table("code_units")

    op.drop_constraint("uq_repository_files_repo_path", "repository_files", type_="unique")
    op.drop_index("ix_repository_files_language", table_name="repository_files")
    op.drop_index("ix_repository_files_content_hash", table_name="repository_files")

    op.drop_column("repository_files", "parsed_at")
    op.drop_column("repository_files", "parse_error")
    op.drop_column("repository_files", "parse_status")
    op.drop_column("repository_files", "language")
    op.drop_column("repository_files", "content_hash")
