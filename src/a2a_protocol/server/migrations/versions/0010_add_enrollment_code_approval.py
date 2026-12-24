"""Link an enrollment code a device issued to the approval it waits for

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("enrollment_codes", sa.Column("approval_id", sa.String(200), nullable=True))
    # Unused codes a device issued before this change never asked anyone: end them.
    op.execute("UPDATE enrollment_codes SET expires_at = 0 WHERE issued_by <> 'admin' AND used_at IS NULL")


def downgrade() -> None:
    op.drop_column("enrollment_codes", "approval_id")
