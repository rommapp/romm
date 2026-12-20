"""Store IGDB collections and the relations between them

Revision ID: 0174_igdb_collections
Revises: 0173_state_save_pairing
Create Date: 2026-12-20 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0174_igdb_collections"
down_revision = "0173_state_save_pairing"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    return [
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
    ]


def upgrade() -> None:
    op.create_table(
        "igdb_collections",
        sa.Column("igdb_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("name", sa.String(length=400), nullable=False),
        sa.Column("slug", sa.String(length=400), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("igdb_id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_igdb_collections_name",
        "igdb_collections",
        ["name"],
        unique=False,
        if_not_exists=True,
    )

    op.create_table(
        "igdb_collection_relations",
        sa.Column("igdb_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=False),
        sa.Column("child_id", sa.Integer(), nullable=False),
        sa.Column("relation_type", sa.String(length=32), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["igdb_collections.igdb_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["child_id"], ["igdb_collections.igdb_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("igdb_id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_igdb_collection_relations_parent_id",
        "igdb_collection_relations",
        ["parent_id"],
        unique=False,
        if_not_exists=True,
    )
    op.create_index(
        "ix_igdb_collection_relations_child_id",
        "igdb_collection_relations",
        ["child_id"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("igdb_collection_relations", if_exists=True)
    op.drop_table("igdb_collections", if_exists=True)
