"""Mirror the searchable ROM text into a narrow, trigger-maintained table

Short searches scan the wide ``roms`` rows. ``rom_search_text`` holds only the
searchable text columns, kept in sync by triggers on ``roms``.

Revision ID: 0164_rom_search_text
Revises: 0163_roms_widen_search_indexes
Create Date: 2026-12-04 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import is_postgresql

# revision identifiers, used by Alembic.
revision = "0164_rom_search_text"
down_revision = "0163_roms_widen_search_indexes"
branch_labels = None
depends_on = None

_COLUMNS = ("name", "fs_name", "search_titles")
_TARGET_COLUMNS = ", ".join(_COLUMNS)

# The anti-join keeps the backfill idempotent, and it runs after the triggers exist.
_BACKFILL_SQL = (
    f"INSERT INTO rom_search_text (rom_id, {_TARGET_COLUMNS})\n"  # nosec B608
    f"SELECT id, {_TARGET_COLUMNS} FROM roms\n"  # nosec B608
    "WHERE NOT EXISTS (\n"
    "    SELECT 1 FROM rom_search_text WHERE rom_search_text.rom_id = roms.id\n"
    ")"
)

_MYSQL_UPSERT = (
    f"INSERT INTO rom_search_text (rom_id, {_TARGET_COLUMNS})\n"  # nosec B608
    f"VALUES (NEW.id, {', '.join(f'NEW.{c}' for c in _COLUMNS)})\n"
    "ON DUPLICATE KEY UPDATE\n"
    + ",\n".join(f"{c} = VALUES({c})" for c in _COLUMNS)
    + ",\nupdated_at = CURRENT_TIMESTAMP"
)

# A byte comparison, so a change the column collation treats as equal
# (`Straße` to `Strasse`) still reaches the mirror.
_MYSQL_UNCHANGED = " AND ".join(
    f"CAST(OLD.{c} AS BINARY) <=> CAST(NEW.{c} AS BINARY)" for c in _COLUMNS
)

_MYSQL_TRIGGERS = {
    "rom_search_text_after_insert": (
        "AFTER INSERT ON roms FOR EACH ROW\n" + _MYSQL_UPSERT
    ),
    "rom_search_text_after_update": (
        "AFTER UPDATE ON roms FOR EACH ROW\n"
        f"BEGIN\nIF NOT ({_MYSQL_UNCHANGED}) THEN\n{_MYSQL_UPSERT};\nEND IF;\nEND"
    ),
}

_POSTGRES_CHANGED = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in _COLUMNS)

# The guard lives in the body, not a trigger WHEN clause: a WHEN clause makes the
# trigger depend on the columns, which would block dropping any of them on `roms`.
_POSTGRES_SYNC_FN = f"""
CREATE OR REPLACE FUNCTION romm_sync_rom_search_text() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NOT ({_POSTGRES_CHANGED}) THEN
        RETURN NULL;
    END IF;
    INSERT INTO rom_search_text (rom_id, {_TARGET_COLUMNS})
    VALUES (NEW.id, {", ".join(f"NEW.{c}" for c in _COLUMNS)})
    ON CONFLICT (rom_id) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS)},
        updated_at = NOW();
    RETURN NULL;
END $$
"""  # nosec B608

_POSTGRES_TRIGGERS = {
    "rom_search_text_after_insert": "AFTER INSERT",
    "rom_search_text_after_update": "AFTER UPDATE",
}


def _roms_collations(conn: sa.Connection) -> dict[str, str | None]:
    """The collation each mirrored column has on `roms`, None for the default."""
    schema = "current_schema()" if is_postgresql(conn) else "database()"
    rows = conn.execute(
        sa.text(
            "SELECT column_name, collation_name FROM information_schema.columns "  # nosec B608
            f"WHERE table_schema = {schema} AND table_name = 'roms' "
            "AND column_name IN :columns"
        ).bindparams(sa.bindparam("columns", expanding=True)),
        {"columns": list(_COLUMNS)},
    )
    return {row[0]: row[1] for row in rows}


def upgrade() -> None:
    conn = op.get_bind()
    # The mirror must collate like `roms` or it matches other rows. PostgreSQL
    # reports the database default as no collation, which stays implicit.
    collations = _roms_collations(conn)

    # Every step is guarded so a re-run after a partial failure recovers cleanly.
    op.create_table(
        "rom_search_text",
        sa.Column(
            "rom_id",
            sa.Integer(),
            sa.ForeignKey("roms.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "name",
            sa.String(length=350, collation=collations.get("name")),
            nullable=True,
        ),
        sa.Column(
            "fs_name",
            sa.String(length=450, collation=collations.get("fs_name")),
            nullable=False,
        ),
        sa.Column(
            "search_titles",
            sa.Text(collation=collations.get("search_titles")),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        if_not_exists=True,
    )

    # Triggers first, so a row written between the steps still reaches the mirror.
    if is_postgresql(conn):
        op.execute(_POSTGRES_SYNC_FN)
        for name, timing in _POSTGRES_TRIGGERS.items():
            op.execute(f"DROP TRIGGER IF EXISTS {name} ON roms")
            op.execute(
                f"CREATE TRIGGER {name} {timing} ON roms\n"
                "    FOR EACH ROW EXECUTE FUNCTION romm_sync_rom_search_text()"
            )
    else:
        for name, definition in _MYSQL_TRIGGERS.items():
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
            op.execute(f"CREATE TRIGGER {name} {definition}")

    op.execute(_BACKFILL_SQL)


def downgrade() -> None:
    if is_postgresql(op.get_bind()):
        for name in _POSTGRES_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name} ON roms")
        op.execute("DROP FUNCTION IF EXISTS romm_sync_rom_search_text()")
    else:
        for name in _MYSQL_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")

    op.drop_table("rom_search_text", if_exists=True)
