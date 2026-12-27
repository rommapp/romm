"""Hide every platform row on a hidden platform's folder, and the same for its ROMs

Revision ID: 0177_hides_on_shared_folders
Revises: 0176_sigil_save_keys
Create Date: 2026-12-26 00:00:00.000000

"""

import posixpath
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "0177_hides_on_shared_folders"
down_revision = "0176_sigil_save_keys"
branch_labels = None
depends_on = None

platforms = sa.table("platforms", sa.column("id"), sa.column("fs_slug"))
roms = sa.table("roms", sa.column("id"), sa.column("platform_id"), sa.column("fs_name"))
hidden_entities = sa.table(
    "hidden_entities",
    sa.column("entity"),
    sa.column("entity_id"),
    sa.column("user_id"),
    sa.column("group_id"),
)


def _folder(fs_slug: str) -> str:
    # The scan matches folder names without case too.
    return posixpath.normpath(fs_slug.strip()).lower()


def _copy_hides(
    connection: sa.Connection, entity: str, groups: list[list[int]]
) -> None:
    """Give each id in a group the hides every other id in it has."""
    group_of = {
        entity_id: index for index, group in enumerate(groups) for entity_id in group
    }
    # Compared here, since NULL principals make the unique constraint pass repeats.
    existing = {
        (row.entity_id, row.user_id, row.group_id)
        for row in connection.execute(
            sa.select(
                hidden_entities.c.entity_id,
                hidden_entities.c.user_id,
                hidden_entities.c.group_id,
            ).where(hidden_entities.c.entity == entity)
        )
        if row.entity_id in group_of
    }
    wanted = {
        (twin_id, user_id, group_id)
        for entity_id, user_id, group_id in existing
        for twin_id in groups[group_of[entity_id]]
    }
    missing = wanted - existing
    if missing:
        connection.execute(
            sa.insert(hidden_entities),
            [
                {
                    "entity": entity,
                    "entity_id": entity_id,
                    "user_id": user_id,
                    "group_id": group_id,
                }
                for entity_id, user_id, group_id in missing
            ],
        )


def upgrade() -> None:
    connection = op.get_bind()

    by_folder: dict[str, list[int]] = defaultdict(list)
    for row in connection.execute(sa.select(platforms.c.id, platforms.c.fs_slug)):
        by_folder[_folder(row.fs_slug)].append(row.id)
    shared = [ids for ids in by_folder.values() if len(ids) > 1]
    if not shared:
        return
    _copy_hides(connection, "platforms", shared)

    for platform_ids in shared:
        by_name: dict[str, list[int]] = defaultdict(list)
        for row in connection.execute(
            sa.select(roms.c.id, roms.c.fs_name).where(
                roms.c.platform_id.in_(platform_ids)
            )
        ):
            by_name[row.fs_name].append(row.id)
        rom_groups = [ids for ids in by_name.values() if len(ids) > 1]
        if rom_groups:
            _copy_hides(connection, "roms", rom_groups)


def downgrade() -> None:
    # A copied hide can't be told from one an admin set.
    pass
