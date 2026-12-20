"""Store one private identity payload per user and platform

Revision ID: 0174_user_identities
Revises: 0173_state_save_pairing
Create Date: 2026-12-20 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0174_user_identities"
down_revision = "0173_state_save_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_identities",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("platform_id", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(length=450), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["platform_id"], ["platforms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "platform_id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_user_identities_platform_id",
        "user_identities",
        ["platform_id"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("user_identities", if_exists=True)
