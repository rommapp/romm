"""Pair a streamed state with the saves archive filed at the same exit

Revision ID: 0173_state_save_pairing
Revises: 0172_roms_search_table
Create Date: 2026-12-12 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0173_state_save_pairing"
down_revision = "0172_roms_search_table"
branch_labels = None
depends_on = None


def _foreign_keys() -> set[str | None]:
    # Alembic has no `if_not_exists` for foreign keys, so read the existing ones.
    inspector = sa.inspect(op.get_bind())
    return {key["name"] for key in inspector.get_foreign_keys("states")}


def upgrade() -> None:
    foreign_keys = _foreign_keys()

    # MariaDB needs the index before the FK it backs.
    with op.batch_alter_table("states", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("save_id", sa.Integer(), nullable=True), if_not_exists=True
        )
        batch_op.create_index("ix_states_save_id", ["save_id"], if_not_exists=True)
        if "fk_states_save_id" not in foreign_keys:
            batch_op.create_foreign_key(
                "fk_states_save_id",
                "saves",
                ["save_id"],
                ["id"],
                ondelete="SET NULL",
            )


def downgrade() -> None:
    foreign_keys = _foreign_keys()

    with op.batch_alter_table("states", schema=None) as batch_op:
        if "fk_states_save_id" in foreign_keys:
            batch_op.drop_constraint("fk_states_save_id", type_="foreignkey")
        batch_op.drop_index("ix_states_save_id", if_exists=True)
        batch_op.drop_column("save_id", if_exists=True)
