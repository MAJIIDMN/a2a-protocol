"""Add approval, snapshot, handoff and group tables

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("request_id", sa.String(length=200), nullable=False),
        sa.Column("task_id", sa.String(length=200), nullable=False),
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("sender", sa.String(length=200), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("decision", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("expires_at", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index(op.f("ix_approvals_context_id"), "approvals", ["context_id"], unique=False)
    op.create_index(op.f("ix_approvals_state"), "approvals", ["state"], unique=False)
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ts", sa.Double(), nullable=False),
        sa.Column("actor", sa.String(length=200), nullable=False),
        sa.Column("token_id", sa.String(length=200), nullable=False),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("target", sa.String(length=400), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_log_ts"), "audit_log", ["ts"], unique=False)
    op.create_table(
        "context_owners",
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("owner", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("context_id"),
    )
    op.create_table(
        "group_sends",
        sa.Column("group_send_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("task_id", sa.String(length=200), nullable=False),
        sa.Column("sender", sa.String(length=200), nullable=False),
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("group_send_id", "agent_id"),
    )
    op.create_table(
        "groups",
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("send_policy", sa.String(length=16), server_default="members", nullable=False),
        sa.PrimaryKeyConstraint("group_id"),
    )
    op.create_table(
        "handoff_offers",
        sa.Column("offer_id", sa.String(length=64), nullable=False),
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("from_agent", sa.String(length=200), nullable=False),
        sa.Column("to_agent", sa.String(length=200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("snapshot_version", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("offer_id"),
    )
    op.create_index(op.f("ix_handoff_offers_context_id"), "handoff_offers", ["context_id"], unique=False)
    op.create_table(
        "snapshots",
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("author", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("context_id", "version"),
    )
    op.create_index(op.f("ix_snapshots_title"), "snapshots", ["title"], unique=False)
    op.add_column(
        "context_participants",
        sa.Column("role", sa.String(length=16), server_default="participant", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("context_participants", "role")
    op.drop_index(op.f("ix_snapshots_title"), table_name="snapshots")
    op.drop_table("snapshots")
    op.drop_index(op.f("ix_handoff_offers_context_id"), table_name="handoff_offers")
    op.drop_table("handoff_offers")
    op.drop_table("groups")
    op.drop_table("group_sends")
    op.drop_table("context_owners")
    op.drop_index(op.f("ix_audit_log_ts"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index(op.f("ix_approvals_state"), table_name="approvals")
    op.drop_index(op.f("ix_approvals_context_id"), table_name="approvals")
    op.drop_table("approvals")
