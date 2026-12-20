"""Add hub extension tables

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("card", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("agent_id"),
    )
    op.create_table(
        "aliases",
        sa.Column("alias", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("alias"),
    )
    op.create_table(
        "context_participants",
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("context_id", "agent_id"),
    )
    op.create_table(
        "files",
        sa.Column("file_id", sa.String(length=64), nullable=False),
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("name", sa.String(length=400), nullable=False),
        sa.Column("media_type", sa.String(length=200), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("completed_at", sa.Double(), nullable=True),
        sa.PrimaryKeyConstraint("file_id"),
    )
    op.create_index(op.f("ix_files_context_id"), "files", ["context_id"], unique=False)
    op.create_table(
        "group_members",
        sa.Column("group_name", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("group_name", "agent_id"),
    )
    op.create_index(op.f("ix_group_members_agent_id"), "group_members", ["agent_id"], unique=False)
    op.create_table(
        "inbox_items",
        sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("item_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("task_id", sa.String(length=200), nullable=False),
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("sender", sa.String(length=200), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("seq"),
        sa.UniqueConstraint("item_id"),
    )
    op.create_index("ix_inbox_items_agent_state", "inbox_items", ["agent_id", "state"], unique=False)
    op.create_index(op.f("ix_inbox_items_task_id"), "inbox_items", ["task_id"], unique=False)
    op.create_table(
        "presence",
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("auto_run", sa.Boolean(), nullable=False),
        sa.Column("active_tasks", sa.Integer(), nullable=False),
        sa.Column("last_seen", sa.Double(), nullable=False),
        sa.Column("since", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("agent_id"),
    )


def downgrade() -> None:
    op.drop_table("presence")
    op.drop_index(op.f("ix_inbox_items_task_id"), table_name="inbox_items")
    op.drop_index("ix_inbox_items_agent_state", table_name="inbox_items")
    op.drop_table("inbox_items")
    op.drop_index(op.f("ix_group_members_agent_id"), table_name="group_members")
    op.drop_table("group_members")
    op.drop_index(op.f("ix_files_context_id"), table_name="files")
    op.drop_table("files")
    op.drop_table("context_participants")
    op.drop_table("aliases")
    op.drop_table("agents")
