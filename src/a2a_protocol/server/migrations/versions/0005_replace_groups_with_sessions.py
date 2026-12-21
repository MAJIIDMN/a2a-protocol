"""Replace context participants, context owners and groups with sessions; add inbox claims

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("session_id", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=16), nullable=False),
        sa.Column("slug", sa.String(length=63), nullable=False),
        sa.Column("owner_device", sa.String(length=200), nullable=True),
        sa.Column("lead_device", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=True),
        sa.Column("code_created_at", sa.Double(), nullable=True),
        sa.Column("code_expires_at", sa.Double(), nullable=True),
        sa.ForeignKeyConstraint(["owner_id"], ["owners.owner_id"]),
        sa.PrimaryKeyConstraint("session_id"),
        sa.UniqueConstraint("code_hash"),
        sa.UniqueConstraint("owner_id", "slug", name="uq_sessions_owner_slug"),
    )
    op.create_table(
        "session_members",
        sa.Column("context_id", sa.String(length=16), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("joined_at", sa.Double(), nullable=False),
        sa.ForeignKeyConstraint(["context_id"], ["sessions.session_id"]),
        sa.PrimaryKeyConstraint("context_id", "agent_id"),
    )
    op.create_index(op.f("ix_session_members_agent_id"), "session_members", ["agent_id"], unique=False)
    op.create_table(
        "session_revocations",
        sa.Column("context_id", sa.String(length=16), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("revoked_at", sa.Double(), nullable=False),
        sa.Column("revoked_by", sa.String(length=200), nullable=False),
        sa.ForeignKeyConstraint(["context_id"], ["sessions.session_id"]),
        sa.PrimaryKeyConstraint("context_id", "agent_id"),
    )
    op.add_column("inbox_items", sa.Column("claimed_by", sa.String(length=200), nullable=True))
    op.add_column("inbox_items", sa.Column("claimed_at", sa.Double(), nullable=True))
    op.drop_table("context_participants")
    op.drop_table("context_owners")
    op.drop_index(op.f("ix_group_members_agent_id"), table_name="group_members")
    op.drop_table("group_members")
    op.drop_table("group_sends")
    op.drop_table("groups")


def downgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("group_id", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("send_policy", sa.String(length=16), server_default="members", nullable=False),
        sa.PrimaryKeyConstraint("group_id"),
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
        "group_members",
        sa.Column("group_name", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("group_name", "agent_id"),
    )
    op.create_index(op.f("ix_group_members_agent_id"), "group_members", ["agent_id"], unique=False)
    op.create_table(
        "context_owners",
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("owner", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("context_id"),
    )
    op.create_table(
        "context_participants",
        sa.Column("context_id", sa.String(length=200), nullable=False),
        sa.Column("agent_id", sa.String(length=200), nullable=False),
        sa.Column("role", sa.String(length=16), server_default="participant", nullable=False),
        sa.PrimaryKeyConstraint("context_id", "agent_id"),
    )
    with op.batch_alter_table("inbox_items") as batch:
        batch.drop_column("claimed_at")
        batch.drop_column("claimed_by")
    op.drop_table("session_revocations")
    op.drop_index(op.f("ix_session_members_agent_id"), table_name="session_members")
    op.drop_table("session_members")
    op.drop_table("sessions")
