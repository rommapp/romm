"""Introduce rom_files table and refactor roms table

Revision ID: 0033_rom_file_and_hashes
Revises: 0032_longer_fs_fields
Create Date: 2024-12-19 23:16:11.053536

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ENUM

from utils.database import CustomJSON, has_column, is_postgresql

# revision identifiers, used by Alembic.
revision = "0033_rom_file_and_hashes"
down_revision = "0032_longer_fs_fields"
branch_labels = None
depends_on = None


def _copy_files(connection: sa.Connection) -> None:
    # An upgrade that stopped after this insert would list every file twice.
    op.execute("DELETE FROM rom_files")
    # JSON_UNQUOTE gives the word null for a JSON null.
    if is_postgresql(connection):
        op.execute("""
            INSERT INTO rom_files (
                rom_id,
                file_name,
                file_path,
                file_size_bytes,
                last_modified,
                crc_hash,
                md5_hash,
                sha1_hash
            )
            SELECT
                r.id AS rom_id,
                file_data->>'filename' AS file_name,
                CASE WHEN not r.multi THEN r.file_path ELSE CONCAT(TRIM(TRAILING '/' FROM r.file_path), '/', r.file_name) END AS file_path,
                COALESCE((file_data->>'size')::numeric::bigint, 0) AS file_size_bytes,
                (file_data->>'last_modified')::float AS last_modified,
                CASE WHEN NOT r.multi THEN r.crc_hash ELSE NULL END AS crc_hash,
                CASE WHEN NOT r.multi THEN r.md5_hash ELSE NULL END AS md5_hash,
                CASE WHEN NOT r.multi THEN r.sha1_hash ELSE NULL END AS sha1_hash
            FROM roms r
            CROSS JOIN jsonb_array_elements(
                CASE WHEN jsonb_typeof(r.files) = 'array' THEN r.files ELSE '[]' END
            ) AS file_data
            WHERE file_data->>'filename' IS NOT NULL
            AND file_data->>'filename' <> '';
            """)
    else:
        op.execute("""
            INSERT INTO rom_files (
                rom_id,
                file_name,
                file_path,
                file_size_bytes,
                last_modified,
                crc_hash,
                md5_hash,
                sha1_hash
            )
            SELECT
                r.id AS rom_id,
                JSON_UNQUOTE(JSON_EXTRACT(file_data, '$.filename')) AS file_name,
                CASE
                    WHEN r.multi = 0 THEN r.file_path
                    ELSE CONCAT(TRIM(TRAILING '/' FROM r.file_path), '/', r.file_name)
                END AS file_path,
                COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(file_data, '$.size')), 'null'), 0) AS file_size_bytes,
                NULLIF(JSON_UNQUOTE(JSON_EXTRACT(file_data, '$.last_modified')), 'null') AS last_modified,
                CASE WHEN r.multi = 0 THEN r.crc_hash ELSE NULL END AS crc_hash,
                CASE WHEN r.multi = 0 THEN r.md5_hash ELSE NULL END AS md5_hash,
                CASE WHEN r.multi = 0 THEN r.sha1_hash ELSE NULL END AS sha1_hash
            FROM roms r,
            JSON_TABLE(r.files, '$[*]'
                COLUMNS (
                    file_data JSON PATH '$'
                )
            ) AS extracted_files
            WHERE JSON_UNQUOTE(JSON_EXTRACT(file_data, '$.filename')) IS NOT NULL
            AND JSON_TYPE(JSON_EXTRACT(file_data, '$.filename')) = 'STRING'
            AND JSON_UNQUOTE(JSON_EXTRACT(file_data, '$.filename')) <> '';
            """)


def upgrade() -> None:
    connection = op.get_bind()

    if is_postgresql(connection):
        rom_file_category_enum = ENUM(
            "GAME",
            "DLC",
            "HACK",
            "MANUAL",
            "PATCH",
            "UPDATE",
            "MOD",
            "DEMO",
            "TRANSLATION",
            "PROTOTYPE",
            name="romfilecategory",
            create_type=False,
        )
        rom_file_category_enum.create(connection, checkfirst=True)
    else:
        rom_file_category_enum = sa.Enum(
            "GAME",
            "DLC",
            "HACK",
            "MANUAL",
            "PATCH",
            "UPDATE",
            "MOD",
            "DEMO",
            "TRANSLATION",
            "PROTOTYPE",
            name="romfilecategory",
        )

    op.create_table(
        "rom_files",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("rom_id", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(length=450), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("last_modified", sa.Float(), nullable=True),
        sa.Column("crc_hash", sa.String(length=100), nullable=True),
        sa.Column("md5_hash", sa.String(length=100), nullable=True),
        sa.Column("sha1_hash", sa.String(length=100), nullable=True),
        sa.Column("category", rom_file_category_enum, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["rom_id"], ["roms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )

    # The first rename also commits the copy, so from then on it is complete.
    if has_column(connection, "roms", "file_name"):
        _copy_files(connection)

    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.alter_column(
            "file_name", new_column_name="fs_name", existing_type=sa.String(length=450)
        )
        batch_op.alter_column(
            "file_name_no_tags",
            new_column_name="fs_name_no_tags",
            existing_type=sa.String(length=450),
        )
        batch_op.alter_column(
            "file_name_no_ext",
            new_column_name="fs_name_no_ext",
            existing_type=sa.String(length=450),
        )
        batch_op.alter_column(
            "file_extension",
            new_column_name="fs_extension",
            existing_type=sa.String(length=100),
        )
        batch_op.alter_column(
            "file_path", new_column_name="fs_path", existing_type=sa.String(length=1000)
        )
        batch_op.drop_column("files", if_exists=True)
        batch_op.drop_column("multi", if_exists=True)
        batch_op.drop_column("file_size_bytes", if_exists=True)


def downgrade() -> None:
    connection = op.get_bind()

    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("multi", sa.Boolean(), nullable=False, server_default="0"),
            if_not_exists=True,
        )
        batch_op.alter_column("multi", server_default=None)
        batch_op.add_column(
            sa.Column("files", CustomJSON(), nullable=True), if_not_exists=True
        )
        batch_op.add_column(
            sa.Column(
                "file_size_bytes", sa.BigInteger(), nullable=False, server_default="0"
            ),
            if_not_exists=True,
        )
        batch_op.alter_column("file_size_bytes", server_default=None)
        batch_op.alter_column(
            "fs_path", new_column_name="file_path", existing_type=sa.String(length=1000)
        )
        batch_op.alter_column(
            "fs_extension",
            new_column_name="file_extension",
            existing_type=sa.String(length=100),
        )
        batch_op.alter_column(
            "fs_name_no_ext",
            new_column_name="file_name_no_ext",
            existing_type=sa.String(length=450),
        )
        batch_op.alter_column(
            "fs_name_no_tags",
            new_column_name="file_name_no_tags",
            existing_type=sa.String(length=450),
        )
        batch_op.alter_column(
            "fs_name", new_column_name="file_name", existing_type=sa.String(length=450)
        )

    if is_postgresql(connection):
        op.execute("""
            WITH aggregated_data AS (
                SELECT
                    rom_id,
                    JSONB_AGG(
                        JSONB_BUILD_OBJECT(
                            'filename', file_name,
                            'size', file_size_bytes,
                            'last_modified', last_modified
                        )
                    ) AS files,
                    COUNT(*) > 1 AS multi,
                    COALESCE(SUM(file_size_bytes), 0) AS total_size
                FROM rom_files
                GROUP BY rom_id
            )
            UPDATE roms
            SET
                files = aggregated_data.files,
                multi = aggregated_data.multi,
                file_size_bytes = aggregated_data.total_size
            FROM aggregated_data
            WHERE roms.id = aggregated_data.rom_id;
            """)
    else:
        op.execute("""
            UPDATE roms
            JOIN (
                SELECT
                    rom_id,
                    JSON_ARRAYAGG(
                        JSON_OBJECT(
                            'filename', file_name,
                            'size', file_size_bytes,
                            'last_modified', last_modified
                        )
                    ) AS files,
                    COUNT(*) > 1 AS multi,
                    COALESCE(SUM(file_size_bytes), 0) AS total_size
                FROM rom_files
                GROUP BY rom_id
            ) AS aggregated_data
            ON roms.id = aggregated_data.rom_id
            SET
                roms.files = aggregated_data.files,
                roms.multi = aggregated_data.multi,
                roms.file_size_bytes = aggregated_data.total_size;
            """)

    op.drop_table("rom_files", if_exists=True)

    if is_postgresql(connection):
        ENUM(name="romfilecategory").drop(connection, checkfirst=True)
