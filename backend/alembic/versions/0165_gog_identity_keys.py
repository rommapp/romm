"""Group ROMs that share a GOG product on a platform as versions of one game

`gog_id` joins `IDENTITY_ID_FIELDS` as provider code 9. This rewrites the
`rom_identity_keys` triggers from 0127 to mirror it, backfills its key rows, and
regroups the platforms that hold one.

Revision ID: 0165_gog_identity_keys
Revises: 0164_add_gog_metadata
Create Date: 2026-12-06 00:00:00.000000

"""

from itertools import batched

import sqlalchemy as sa
from alembic import op

from utils.database import is_postgresql
from utils.sibling_groups import sibling_groups

# revision identifiers, used by Alembic.
revision = "0165_gog_identity_keys"
down_revision = "0164_add_gog_metadata"
branch_labels = None
depends_on = None

TABLE = "rom_identity_keys"
GROUPS_TABLE = "rom_sibling_groups"
GOG_PROVIDER = 9
_COLUMNS = "provider, platform_id, provider_id, rom_id"
_BATCH_SIZE = 1000

# Frozen snapshots of `IDENTITY_ID_FIELDS`, as in 0127, so a later provider
# cannot change what this revision installs.
PROVIDERS_BEFORE = (
    (0, "igdb_id"),
    (1, "moby_id"),
    (2, "ss_id"),
    (3, "launchbox_id"),
    (4, "ra_id"),
    (5, "hasheous_id"),
    (6, "tgdb_id"),
    (7, "steam_id"),
    (8, "flashpoint_id"),
)
PROVIDERS_AFTER = (*PROVIDERS_BEFORE, (GOG_PROVIDER, "gog_id"))


def _as_provider_id(pg: bool, expression: str) -> str:
    return f"CAST({expression} AS {'VARCHAR' if pg else 'CHAR'})"


def _install_triggers(pg: bool, providers: tuple[tuple[int, str], ...]) -> None:
    """Replace the 0127 triggers with ones that mirror `providers`."""
    tracked = ["platform_id"] + [column for _, column in providers]
    if pg:
        unchanged = " AND ".join(
            f"NEW.{c} IS NOT DISTINCT FROM OLD.{c}" for c in tracked
        )
        inserts = "\n".join(
            f"    IF NEW.{column} IS NOT NULL THEN\n"  # nosec B608
            f"        INSERT INTO {TABLE} ({_COLUMNS})\n"
            f"        VALUES ({code}, NEW.platform_id, "
            f"{_as_provider_id(True, f'NEW.{column}')}, NEW.id)\n"
            f"        ON CONFLICT DO NOTHING;\n"
            f"    END IF;"
            for code, column in providers
        )
        op.execute(f"""
CREATE OR REPLACE FUNCTION romm_sync_rom_identity_keys() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF {unchanged} THEN
            RETURN NULL;
        END IF;
        DELETE FROM {TABLE} WHERE rom_id = NEW.id;
    END IF;

{inserts}

    RETURN NULL;
END $$
""")  # nosec B608
        return

    unchanged = " AND ".join(f"NEW.{c} <=> OLD.{c}" for c in tracked)
    inserts = "\n".join(
        f"IF NEW.{column} IS NOT NULL THEN\n"  # nosec B608
        f"INSERT IGNORE INTO {TABLE} ({_COLUMNS}) "
        f"VALUES ({code}, NEW.platform_id, "
        f"{_as_provider_id(False, f'NEW.{column}')}, NEW.id);\n"
        "END IF;"
        for code, column in providers
    )
    op.execute(f"DROP TRIGGER IF EXISTS {TABLE}_ai")
    op.execute(f"DROP TRIGGER IF EXISTS {TABLE}_au")
    op.execute(
        f"CREATE TRIGGER {TABLE}_ai AFTER INSERT ON roms\n"
        f"FOR EACH ROW\nBEGIN\n{inserts}\nEND"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_au AFTER UPDATE ON roms\n"  # nosec B608
        f"FOR EACH ROW\nBEGIN\n"
        f"IF NOT ({unchanged}) THEN\n"
        f"DELETE FROM {TABLE} WHERE rom_id = NEW.id;\n"
        f"{inserts}\n"
        f"END IF;\n"
        f"END"
    )


def _gog_platform_ids(connection: sa.Connection) -> list[int]:
    return list(
        connection.execute(
            sa.text(
                f"SELECT DISTINCT platform_id FROM {TABLE} WHERE provider = :code"  # nosec B608
            ),
            {"code": GOG_PROVIDER},
        ).scalars()
    )


def _regroup(connection: sa.Connection, platform_ids: list[int]) -> None:
    """Rebuild the sibling groups of the ROMs on `platform_ids` from their keys."""
    if not platform_ids:
        return
    scope = {"platform_ids": platform_ids}
    in_scope = sa.bindparam("platform_ids", expanding=True)
    rows = connection.execute(
        sa.text(
            f"SELECT rom_id, provider, platform_id, provider_id FROM {TABLE} "  # nosec B608
            "WHERE platform_id IN :platform_ids"
        ).bindparams(in_scope),
        scope,
    ).all()
    groups = sibling_groups(
        (rom_id, (provider, platform_id, provider_id))
        for rom_id, provider, platform_id, provider_id in rows
    )

    rom_ids = (
        connection.execute(
            sa.text(
                "SELECT id FROM roms WHERE platform_id IN :platform_ids"
            ).bindparams(in_scope),
            scope,
        )
        .scalars()
        .all()
    )
    delete = sa.text(
        f"DELETE FROM {GROUPS_TABLE} WHERE rom_id IN :rom_ids"  # nosec B608
    ).bindparams(sa.bindparam("rom_ids", expanding=True))
    for chunk in batched(rom_ids, _BATCH_SIZE, strict=False):
        connection.execute(delete, {"rom_ids": list(chunk)})

    insert = sa.text(
        f"INSERT INTO {GROUPS_TABLE} (rom_id, group_id) VALUES (:rom_id, :group_id)"  # nosec B608
    )
    for group_chunk in batched(groups.items(), _BATCH_SIZE, strict=False):
        connection.execute(
            insert,
            [
                {"rom_id": rom_id, "group_id": group_id}
                for rom_id, group_id in group_chunk
            ],
        )


def upgrade() -> None:
    connection = op.get_bind()
    pg = is_postgresql(connection)

    # Before the backfill, so a ROM written between the two still gets its key.
    _install_triggers(pg, PROVIDERS_AFTER)

    select = (
        f"SELECT {GOG_PROVIDER}, platform_id, {_as_provider_id(pg, 'gog_id')}, id "  # nosec B608
        "FROM roms WHERE gog_id IS NOT NULL"
    )
    if pg:
        op.execute(
            f"INSERT INTO {TABLE} ({_COLUMNS})\n{select}\nON CONFLICT DO NOTHING"  # nosec B608
        )
    else:
        op.execute(f"INSERT IGNORE INTO {TABLE} ({_COLUMNS})\n{select}")  # nosec B608

    _regroup(connection, _gog_platform_ids(connection))


def downgrade() -> None:
    connection = op.get_bind()
    pg = is_postgresql(connection)

    _install_triggers(pg, PROVIDERS_BEFORE)

    platform_ids = _gog_platform_ids(connection)
    op.execute(f"DELETE FROM {TABLE} WHERE provider = {GOG_PROVIDER}")  # nosec B608
    _regroup(connection, platform_ids)
