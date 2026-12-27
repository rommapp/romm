"""Add support for multiple regions and languages

Revision ID: 0012_add_regions_languages
Revises: 0011_drop_has_cover
Create Date: 2023-12-03 10:54:46.859106

"""

import sqlalchemy as sa
from alembic import op

from utils.database import CustomJSON, has_column, is_postgresql

# revision identifiers, used by Alembic.
revision = "0012_add_regions_languages"
down_revision = "0011_drop_has_cover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()

    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("regions", CustomJSON(), nullable=True), if_not_exists=True
        )
        batch_op.add_column(
            sa.Column("languages", CustomJSON(), nullable=True), if_not_exists=True
        )

    if not has_column(connection, "roms", "region"):
        return

    with op.batch_alter_table("roms", schema=None) as batch_op:
        # Set default values for languages and regions
        if is_postgresql(connection):
            batch_op.execute("UPDATE roms SET languages = jsonb_build_array()")
            batch_op.execute("UPDATE roms SET regions = jsonb_build_array(region)")
        else:
            batch_op.execute("UPDATE roms SET languages = JSON_ARRAY()")
            batch_op.execute("UPDATE roms SET regions = JSON_ARRAY(region)")
        batch_op.drop_column("region", if_exists=True)


def downgrade() -> None:
    connection = op.get_bind()

    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("region", sa.VARCHAR(length=20), nullable=True),
            if_not_exists=True,
        )

    with op.batch_alter_table("roms", schema=None) as batch_op:
        if is_postgresql(connection):
            batch_op.execute("UPDATE roms SET region = regions->>0")
        else:
            batch_op.execute("UPDATE roms SET region = JSON_EXTRACT(regions, '$[0]')")
        batch_op.drop_column("languages", if_exists=True)
        batch_op.drop_column("regions", if_exists=True)
