"""Create users table and add nullable user_id ownership + user-scoped repo uniqueness

Revision ID: 0011_phase9_users
Revises: 0010_phase7_comparison
Create Date: 2026-12-15 03:50:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0011_phase9_users"
down_revision: Union[str, None] = "0010_phase7_comparison"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    # Preserve all existing repositories cleanly while allowing distinct users
    # to independently connect the same GitHub repository full_name.
    op.drop_index("ix_repositories_full_name", table_name="repositories")
    op.create_index("ix_repositories_full_name", "repositories", ["full_name"], unique=False)

    op.add_column(
        "repositories",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_repositories_user_id",
        "repositories",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_repositories_user_id", "repositories", ["user_id"], unique=False)
    op.create_unique_constraint(
        "uq_repositories_user_full_name",
        "repositories",
        ["user_id", "full_name"],
    )

    op.add_column(
        "conversations",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_conversations_user_id",
        "conversations",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_conversations_user_id", "conversations", ["user_id"], unique=False)

    op.add_column(
        "agent_runs",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_agent_runs_user_id",
        "agent_runs",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_agent_runs_user_id", "agent_runs", ["user_id"], unique=False)

    op.add_column(
        "comparisons",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_comparisons_user_id",
        "comparisons",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_comparisons_user_id", "comparisons", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_comparisons_user_id", table_name="comparisons")
    op.drop_constraint("fk_comparisons_user_id", "comparisons", type_="foreignkey")
    op.drop_column("comparisons", "user_id")

    op.drop_index("ix_agent_runs_user_id", table_name="agent_runs")
    op.drop_constraint("fk_agent_runs_user_id", "agent_runs", type_="foreignkey")
    op.drop_column("agent_runs", "user_id")

    op.drop_index("ix_conversations_user_id", table_name="conversations")
    op.drop_constraint("fk_conversations_user_id", "conversations", type_="foreignkey")
    op.drop_column("conversations", "user_id")

    op.drop_constraint("uq_repositories_user_full_name", "repositories", type_="unique")
    op.drop_index("ix_repositories_user_id", table_name="repositories")
    op.drop_constraint("fk_repositories_user_id", "repositories", type_="foreignkey")
    op.drop_column("repositories", "user_id")

    op.drop_index("ix_repositories_full_name", table_name="repositories")
    op.create_index("ix_repositories_full_name", "repositories", ["full_name"], unique=True)

    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
