"""Add user-scoped identity payloads and optional save associations

Revision ID: 0173_user_identities
Revises: 0172_roms_search_table
Create Date: 2026-12-17 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0173_user_identities"
down_revision = "0172_roms_search_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_identities",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("platform_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("format_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("file_name", sa.String(length=450), nullable=False),
        sa.Column("file_name_no_tags", sa.String(length=450), nullable=False),
        sa.Column("file_name_no_ext", sa.String(length=450), nullable=False),
        sa.Column("file_extension", sa.String(length=100), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column(
            "file_size_bytes", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("content_hash", sa.String(length=32), nullable=True),
        sa.Column(
            "missing_from_fs", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["platform_id"], ["platforms.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "user_id", "platform_id", name="uq_user_identities_user_platform"
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_user_identities_user_id",
        "user_identities",
        ["user_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_user_identities_platform_id",
        "user_identities",
        ["platform_id"],
        if_not_exists=True,
    )

    existing_fks = {
        key["name"] for key in sa.inspect(op.get_bind()).get_foreign_keys("saves")
    }
    with op.batch_alter_table("saves", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("identity_id", sa.Integer(), nullable=True),
            if_not_exists=True,
        )
        batch_op.create_index(
            "ix_saves_identity_id", ["identity_id"], if_not_exists=True
        )
        if "fk_saves_identity_id" not in existing_fks:
            batch_op.create_foreign_key(
                "fk_saves_identity_id",
                "user_identities",
                ["identity_id"],
                ["id"],
                ondelete="SET NULL",
            )


def downgrade() -> None:
    existing_fks = {
        key["name"] for key in sa.inspect(op.get_bind()).get_foreign_keys("saves")
    }
    with op.batch_alter_table("saves", schema=None) as batch_op:
        if "fk_saves_identity_id" in existing_fks:
            batch_op.drop_constraint("fk_saves_identity_id", type_="foreignkey")
        batch_op.drop_index("ix_saves_identity_id", if_exists=True)
        batch_op.drop_column("identity_id", if_exists=True)

    op.drop_table("user_identities", if_exists=True)
