"""Add collection_editors table and collections.version

Revision ID: 0164_collection_editors
Revises: 0163_roms_widen_search_indexes
Create Date: 2026-12-06 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import has_column

# revision identifiers, used by Alembic.
revision = "0164_collection_editors"
down_revision = "0163_roms_widen_search_indexes"
branch_labels = None
depends_on = None

USER_INDEX_NAME = "ix_collection_editors_user_id"


def upgrade() -> None:
    op.create_table(
        "collection_editors",
        sa.Column("collection_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["collections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("collection_id", "user_id"),
        if_not_exists=True,
    )
    op.create_index(
        USER_INDEX_NAME,
        "collection_editors",
        ["user_id"],
        unique=False,
        if_not_exists=True,
    )
    if not has_column(op.get_bind(), "collections", "version"):
        op.add_column(
            "collections",
            sa.Column(
                "version", sa.Integer(), nullable=False, server_default=sa.text("1")
            ),
        )


def downgrade() -> None:
    if has_column(op.get_bind(), "collections", "version"):
        op.drop_column("collections", "version")
    op.drop_table("collection_editors", if_exists=True)
