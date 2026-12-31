"""Guard the models against drifting away from the migrated schema.

The test database is built from the migrations, so an index declared in one but
not the other goes unnoticed until autogenerate proposes dropping it.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import alembic.config
import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import DefaultClause, FetchedValue, Table, UniqueConstraint
from sqlalchemy.sql.schema import NULL_UNSPECIFIED
from tests.factories import make_platform, make_rom, make_save

import models
from config.config_manager import config_manager as cm
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler, db_rom_handler, db_user_handler
from handler.database.base_handler import sync_engine
from logger.logger import log
from models.base import BaseModel
from models.collection import Collection, SmartCollection
from models.platform import Platform
from models.rom import FULL_PATH_HASH_LENGTH, Rom, RomFile, compute_full_path_hash
from models.user import User
from utils.database import (
    AUTOGENERATE_EXEMPT_INDEX_NAMES,
    HLTB_MAIN_STORY_COLUMN,
    POSTGRESQL_FK_INDEXES,
    ROMS_SEARCH_COVER_INDEX,
    ROMS_SEARCH_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_TRGM_INDEX,
    SEARCH_TITLES_COLUMN,
    SORTABLE_NULLABLE_ROM_COLUMNS,
    column_collation,
    describe_server,
    exact_collation,
    full_path_digest_sql,
    get_db_url,
    has_column,
    is_mariadb,
    is_postgresql,
    rom_desc_index_name,
    rom_sort_index_name,
    rom_unset_flag_column,
)
from utils.roms_columns import (
    ARCADEDB_FED_COLUMNS,
    ARCADEDB_METADATA_COLUMN,
    FULL_PATH_HASH_COLUMN,
    GENRE_SOURCE_COLUMN,
    GENRES_COLUMN,
    GOG_METADATA_COLUMN,
    GOG_ONLY_FED_COLUMNS,
    IFDB_FED_COLUMNS,
    IFDB_METADATA_COLUMN,
    ROMS_METADATA_VIEW_COLUMNS,
    STEAM_METADATA_COLUMN,
    STORE_FED_COLUMNS,
    arcadedb_fed_columns,
    drop_roms_columns,
    ensure_roms_columns,
    gog_fed_columns,
    has_server_default,
    ifdb_fed_columns,
    provider_fed_columns,
    rebuild_generated_columns,
    store_fed_columns,
)

# `compare_metadata` yields flat tuples for schema-level diffs, and a list of
# tuples for column-level ones. Only these two name an index.
INDEX_DIFF_OPS = frozenset({"add_index", "remove_index"})


def _leading_columns(table: Table) -> set[str]:
    """Names of the columns a lookup on this table can start from."""
    groups = [list(table.primary_key.columns)]
    groups += [list(index.columns) for index in table.indexes]
    groups += [
        list(constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    return {columns[0].name for columns in groups if columns}


def test_no_index_drift_between_models_and_migrations():
    """Every migrated index is declared on its model, and vice versa.

    A failure names the index: declare it in the model's `__table_args__`, or in
    `AUTOGENERATE_EXEMPT_INDEX_NAMES` if it is dialect-specific.
    """
    models.load_all_models()

    with sync_engine.connect() as connection:
        context = MigrationContext.configure(connection)
        drift = [
            f"{diff[0]}: {diff[1].name} on {diff[1].table.name}"
            for diff in compare_metadata(context, BaseModel.metadata)
            if not isinstance(diff, list)
            and diff[0] in INDEX_DIFF_OPS
            and diff[1].name not in AUTOGENERATE_EXEMPT_INDEX_NAMES
        ]

    assert drift == []


def test_no_column_drift_between_models_and_migrations():
    """Every mapped column exists in the migrated schema with the same nullability."""
    models.load_all_models()

    with sync_engine.connect() as connection:
        inspector = sa.inspect(connection)
        # A view reflects every column as nullable, whatever the model says.
        views = set(inspector.get_view_names())
        drift = []
        for table in BaseModel.metadata.sorted_tables:
            if table.name in views:
                continue
            reflected = {
                column["name"]: column["nullable"]
                for column in inspector.get_columns(table.name)
            }
            for column in table.columns:
                if column.name not in reflected:
                    drift.append(f"missing: {table.name}.{column.name}")
                elif column.nullable != reflected[column.name]:
                    drift.append(
                        f"nullable: {table.name}.{column.name} "
                        f"model={column.nullable} db={reflected[column.name]}"
                    )

    assert drift == []


def _is_database_filled(value: object) -> bool:
    # `DefaultClause` is a literal default the ORM could write itself.
    return isinstance(value, FetchedValue) and not isinstance(value, DefaultClause)


def test_database_filled_columns_declare_their_nullability():
    """Every database-filled column passes `nullable=`, or autogenerate never compares it."""
    models.load_all_models()

    undeclared = [
        f"{table.name}.{column.name}"
        for table in BaseModel.metadata.sorted_tables
        for column in table.columns
        if any(
            _is_database_filled(value)
            for value in (column.server_default, column.server_onupdate)
        )
        # The same private flag alembic's `_nullability_might_be_unset` reads.
        and column._user_defined_nullable is NULL_UNSPECIFIED
    ]

    assert undeclared == []


def test_postgresql_fk_indexes_cover_every_unindexed_foreign_key():
    """`POSTGRESQL_FK_INDEXES` holds exactly the foreign keys that need it.

    MariaDB and MySQL index a foreign key implicitly unless its column already
    leads an index; PostgreSQL does not.
    """
    models.load_all_models()

    expected = {
        (table.name, f"ix_{table.name}_{column}", column)
        for table in BaseModel.metadata.tables.values()
        for constraint in table.foreign_key_constraints
        for column in [c.name for c in constraint.columns]
        if len(constraint.columns) == 1 and column not in _leading_columns(table)
    }

    assert expected == set(POSTGRESQL_FK_INDEXES)


@pytest.mark.parametrize(
    "fs_path,fs_name",
    [
        ("roms/nes", "Game (USA).zip"),
        ("roms/nes/Hacks & Tra'nslations", "Zelda [T-Eng].nes"),
        ("roms/nes/Ünïcøde", "Pokémon Édition Rouge.gb"),
        ("", ""),
        (None, None),
    ],
)
def test_the_migrated_full_path_digest_matches_the_models(
    fs_path: str | None, fs_name: str | None
):
    """0126 backfills `full_path_hash` in SQL; the app writes it from Python.

    A mismatch would make every pre-existing rom look new to the unique index.
    """
    with sync_engine.connect() as connection:
        digest: str = connection.execute(
            sa.text(
                f"SELECT {full_path_digest_sql(connection)} FROM "
                "(SELECT :fs_path AS fs_path, :fs_name AS fs_name) AS one_rom"
            ),
            {"fs_path": fs_path, "fs_name": fs_name},
        ).scalar_one()

    assert digest == compute_full_path_hash(fs_path, fs_name)


def _load_migration(filename: str) -> ModuleType:
    """Import a revision by file name, which no package path can reach."""
    path = Path(__file__).parent.parent / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    return migration


# Columns by nullability and indexes by (columns, uniqueness).
TableSchema = tuple[
    dict[str, bool], dict[str | None, tuple[tuple[str | None, ...], bool]]
]


def _schema_of(connection: sa.Connection, table: str) -> TableSchema:
    inspector = sa.inspect(connection)
    return (
        {column["name"]: column["nullable"] for column in inspector.get_columns(table)},
        {
            index["name"]: (tuple(index["column_names"]), bool(index["unique"]))
            for index in inspector.get_indexes(table)
        },
    )


def _replay(connection: sa.Connection, filename: str) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _load_migration(filename).upgrade()


# The latest revision to rebuild the roms_facets triggers. Replaying an earlier
# one narrows them to its own column list, so a test that does replays this one.
FACET_TRIGGERS_REVISION = "0175_ifdb_metadata.py"

# The last revision to define the `rom_identity_keys` triggers.
IDENTITY_TRIGGERS_REVISION = "0181_demoscene_identity_keys.py"


# None of these is touched by a later revision, so replaying one over the
# migrated schema has to leave that schema exactly as it found it.
@pytest.mark.parametrize(
    "filename,table",
    [
        ("0111_physical_roms.py", "roms"),
        ("0120_container_adoptions.py", "streaming_container_adoptions"),
        ("0122_rom_similarity.py", "rom_similarity"),
        ("0126_unique_rom_full_path.py", "roms"),
        ("0128_hltb_main_story_column.py", "roms"),
        ("0130_notifications.py", "notifications"),
        ("0131_notification_channels.py", "notification_channels"),
        ("0132_audit_events.py", "audit_events"),
        ("0135_drop_play_session_sync_link.py", "play_sessions"),
        ("0136_deleted_assets.py", "deleted_assets"),
        ("0138_exact_save_slots.py", "saves"),
        ("0139_rom_user_pinned_media.py", "rom_user"),
        ("0140_device_save_sync_baseline.py", "device_save_sync"),
        ("0141_device_capabilities.py", "devices"),
        ("0142_state_core.py", "states"),
        ("0143_sibling_platform_names.py", "platforms"),
        ("0144_user_oidc_sub.py", "users"),
        ("0145_drop_derivable_columns.py", "rom_file_doc_meta"),
        ("0146_roms_search_aliases.py", "roms"),
        ("0147_rom_file_title_ids.py", "rom_files"),
        ("0148_rom_age_limits.py", "roms"),
        ("0148_rom_age_limits.py", "roms_facets"),
        ("0148_rom_age_limits.py", "permission_groups"),
        ("0148_rom_age_limits.py", "users"),
        ("0151_state_content_hash.py", "states"),
        ("0157_rom_custom_sort_key_flag.py", "roms"),
        ("0161_save_channels.py", "channels"),
        ("0161_save_channels.py", "snapshots"),
        ("0161_save_channels.py", "snapshot_states"),
        ("0161_save_channels.py", "snapshot_pins"),
        ("0161_save_channels.py", "device_channel_sync"),
        ("0161_save_channels.py", "saves"),
        ("0161_save_channels.py", "states"),
        ("0161_save_channels.py", "screenshots"),
        ("0161_save_channels.py", "rom_files"),
        ("0164_player_count_unset.py", "roms"),
        ("0164_player_count_unset.py", "roms_facets"),
        ("0166_steam_library.py", "roms"),
        ("0166_steam_library.py", "users"),
        ("0166_steam_library.py", "steam_library_entries"),
        ("0167_user_steam_progression.py", "users"),
        ("0168_rom_release_types.py", "roms"),
        ("0168_rom_release_types.py", "roms_facets"),
        ("0171_arcadedb_metadata.py", "roms"),
        ("0171_arcadedb_metadata.py", "roms_facets"),
        ("0175_ifdb_metadata.py", "roms"),
        ("0175_ifdb_metadata.py", "roms_facets"),
        ("0178_genre_source.py", "roms"),
        ("0178_genre_source.py", "roms_facets"),
        ("0180_sgdb_metadata.py", "roms"),
    ],
)
def test_a_revision_replayed_over_the_migrated_schema_is_a_no_op(
    filename: str, table: str
):
    with sync_engine.begin() as connection:
        before = _schema_of(connection, table)
        _replay(connection, filename)

        assert _schema_of(connection, table) == before
        _replay(connection, FACET_TRIGGERS_REVISION)


def test_the_rom_file_category_revision_adds_game_to_an_enum_made_without_it():
    """0062 upgrades a romfilecategory enum that has no GAME value."""
    migration = _load_migration("0062_rom_file_category_enum.py")

    with sync_engine.connect() as connection:
        if not is_postgresql(connection):
            pytest.skip("only PostgreSQL keeps the enum as a type of its own")

        # A schema of its own, so the shared enum and table stay as migrated.
        connection.execute(sa.text("CREATE SCHEMA pre_game_category"))
        connection.execute(sa.text("SET search_path TO pre_game_category"))
        connection.execute(
            sa.text(
                "CREATE TYPE romfilecategory AS ENUM ('DLC', 'HACK', 'MANUAL',"
                " 'PATCH', 'UPDATE', 'MOD', 'DEMO', 'TRANSLATION', 'PROTOTYPE')"
            )
        )
        connection.execute(sa.text("CREATE TABLE rom_files (category romfilecategory)"))
        connection.execute(sa.text("INSERT INTO rom_files VALUES ('DLC')"))
        connection.commit()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                migration.upgrade()

            labels: str = connection.execute(
                sa.text("SELECT enum_range(NULL::romfilecategory)::text")
            ).scalar_one()
            category: str = connection.execute(
                sa.text("SELECT category::text FROM rom_files")
            ).scalar_one()
        finally:
            connection.rollback()
            connection.execute(sa.text("RESET search_path"))
            connection.execute(sa.text("DROP SCHEMA pre_game_category CASCADE"))
            connection.commit()

    # GAME lands ahead of DLC, where a fresh install has it.
    assert labels.startswith("{GAME,DLC,")
    assert category == "DLC"


def test_the_play_session_sync_link_revision_reverses_and_replays():
    """0135 drops a column whose constraint each dialect handles differently.

    MariaDB and MySQL index the foreign key themselves and refuse to drop the
    column while it stands; PostgreSQL takes both with the column and needs the
    index 0124 made. Each step is guarded, so both directions replay.
    """
    migration = _load_migration("0135_drop_play_session_sync_link.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "play_sessions")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert has_column(connection, "play_sessions", "sync_session_id")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert not has_column(connection, "play_sessions", "sync_session_id")
        assert _schema_of(connection, "play_sessions") == before


def test_the_rom_user_note_columns_revision_reverses_and_replays():
    migration = _load_migration("0179_drop_rom_user_note_columns.py")
    columns = ("note_raw_markdown", "note_is_public")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "rom_user")
        assert not any(has_column(connection, "rom_user", name) for name in columns)

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert all(has_column(connection, "rom_user", name) for name in columns)

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "rom_user") == before


def test_the_device_capabilities_revision_reverses_and_replays():
    migration = _load_migration("0141_device_capabilities.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "devices")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "devices", "capabilities")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "devices") == before


def test_the_state_core_revision_reverses_and_replays():
    migration = _load_migration("0142_state_core.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "states")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "states", "core")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "states") == before


def test_the_state_content_hash_revision_reverses_and_replays():
    migration = _load_migration("0151_state_content_hash.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "states")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "states", "content_hash")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "states") == before


def test_the_cross_user_smart_scopes_revision_empties_only_those_caches(
    admin_user: User, editor_user: User
):
    migration = _load_migration("0152_cross_user_smart_scopes.py")
    private, public = (
        db_collection_handler.add_collection(
            Collection(
                name=name, description="", user_id=admin_user.id, is_public=is_public
            ),
            visibility=UNRESTRICTED,
        )
        for name, is_public in (("Secret", False), ("Shared", True))
    )
    borrowed, own, borrowed_public = (
        db_collection_handler.add_smart_collection(
            SmartCollection(
                name="Scoped",
                user_id=owner.id,
                rom_ids=[1, 2],
                path_covers_small=["cover"],
                filter_criteria={"collection_id": scope.id},
            )
        )
        for owner, scope in (
            (editor_user, private),
            (admin_user, private),
            (editor_user, public),
        )
    )

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    cleared = db_collection_handler.get_smart_collection(borrowed.id)
    assert cleared is not None
    assert (cleared.rom_ids, cleared.path_covers_small) == ([], [])
    for kept_id in (own.id, borrowed_public.id):
        kept = db_collection_handler.get_smart_collection(kept_id)
        assert kept is not None
        assert (kept.rom_ids, kept.path_covers_small) == ([1, 2], ["cover"])


def test_the_user_oidc_sub_revision_reverses_and_replays():
    migration = _load_migration("0144_user_oidc_sub.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "users")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "users", "oidc_sub")
            assert not has_column(connection, "users", "oidc_issuer")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "users") == before


def test_the_user_steam_progression_revision_reverses_and_replays():
    migration = _load_migration("0167_user_steam_progression.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "users")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "users", "steam_progression")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "users") == before


def test_the_users_ra_login_revision_reverses_and_replays():
    migration = _load_migration("0165_users_ra_login.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "users")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "users", "ra_login_sealed")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "users") == before


def test_the_users_ra_login_revision_clears_logins_from_the_old_collect_flow(
    admin_user: User,
):
    """A login collected from an emulator may be for an account never linked in RomM."""
    migration = _load_migration("0165_users_ra_login.py")
    db_user_handler.update_user(admin_user.id, {"ra_login_sealed": "collected"})

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        left = connection.execute(
            sa.text("SELECT ra_login_sealed FROM users WHERE id = :id"),
            {"id": admin_user.id},
        ).scalar_one()

    assert left is None


def test_the_derivable_columns_revision_reverses_and_replays(admin_user: User):
    """0145 drops a foreign key MariaDB and MySQL named for themselves in 0110."""
    migration = _load_migration("0145_drop_derivable_columns.py")
    tables = ("smart_collections", "rom_file_doc_meta")
    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Smart",
            user_id=admin_user.id,
            rom_ids=[1, 2, 3],
            filter_criteria={},
        )
    )

    with sync_engine.begin() as connection:
        before = {table: _schema_of(connection, table) for table in tables}
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            columns = {
                (table, c["name"]): c
                for table in tables
                for c in sa.inspect(connection).get_columns(table)
            }
            assert not columns[("rom_file_doc_meta", "rom_id")]["nullable"]
            assert columns[("smart_collections", "rom_count")]["default"] is None
            rom_count: int = connection.execute(
                sa.text("SELECT rom_count FROM smart_collections WHERE id = :id"),
                {"id": smart.id},
            ).scalar_one()
            assert rom_count == 3

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert {table: _schema_of(connection, table) for table in tables} == before


def test_the_search_titles_revision_reverses_replays_and_fills(platform: Platform):
    """0146 swaps the search index and fills existing rows, resuming a partial run."""
    migration = _load_migration("0146_roms_search_aliases.py")
    first = make_rom(
        platform, "Final Fantasy VII", igdb_metadata={"alternative_names": ["FF7"]}
    )
    second = make_rom(platform, "Chrono Trigger")

    def titles(connection: sa.Connection) -> dict[int, str | None]:
        rows = connection.execute(
            sa.text("SELECT id, search_titles FROM roms WHERE id IN (:a, :b)"),
            {"a": first.id, "b": second.id},
        )
        return dict(rows.all())

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        expected = titles(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", SEARCH_TITLES_COLUMN)
            indexes = _schema_of(connection, "roms")[1]
            assert ROMS_SEARCH_FULLTEXT_INDEX not in indexes
            assert ROMS_SEARCH_TITLES_TRGM_INDEX not in indexes
            migration.downgrade()

            migration.upgrade()
            assert titles(connection) == expected

            connection.execute(
                sa.text("UPDATE roms SET search_titles = NULL WHERE id = :id"),
                {"id": second.id},
            )
            migration.upgrade()
            assert titles(connection) == expected

        assert _schema_of(connection, "roms") == before
    assert (
        expected[first.id]
        == "\x1f final fantasy vii\x1f final fantasy vii zip\x1f ff7\x1f"
    )


def test_the_search_table_revision_reverses_replays_and_backfills(platform: Platform):
    """0172 moves the search index to `roms_search` and back, resuming a partial fill."""
    migration = _load_migration("0172_roms_search_table.py")
    first = make_rom(platform, "Final Fantasy VII", fs_stem="ff7")
    second = make_rom(platform, "Pokémon Red", fs_stem="pkmn")

    def titles(connection: sa.Connection) -> dict[int, str]:
        rows = connection.execute(sa.text("SELECT rom_id, titles FROM roms_search"))
        return {
            rom_id: value
            for rom_id, value in rows.all()
            if rom_id in (first.id, second.id)
        }

    with sync_engine.begin() as connection:
        before = {t: _schema_of(connection, t) for t in ("roms", "roms_search")}
        expected = titles(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not sa.inspect(connection).has_table("roms_search")
            if not is_postgresql(connection):
                roms_indexes = _schema_of(connection, "roms")[1]
                assert ROMS_SEARCH_FULLTEXT_INDEX in roms_indexes
                assert ROMS_SEARCH_COVER_INDEX not in roms_indexes
            # 0168's titles: the name only lowercased, and no filename.
            assert connection.scalar(
                sa.text("SELECT search_titles FROM roms WHERE id = :id"),
                {"id": second.id},
            ) == ("\x1fpokémon red\x1f")
            migration.downgrade()

            migration.upgrade()
            assert titles(connection) == expected

            connection.execute(
                sa.text("DELETE FROM roms_search WHERE rom_id = :id"), {"id": second.id}
            )
            migration.upgrade()
            assert titles(connection) == expected

        assert {t: _schema_of(connection, t) for t in before} == before
    assert expected[first.id] == "\x1f final fantasy vii\x1f ff7 zip\x1f"
    assert expected[second.id] == "\x1f pokemon red\x1f pkmn zip\x1f"


def test_the_sibling_groups_revision_reverses_replays_and_backfills(
    platform: Platform,
):
    """0162 groups a chain of different provider ids into one game."""
    migration = _load_migration("0162_rom_sibling_groups.py")
    first = make_rom(platform, "Chain (USA)", igdb_id=10)
    bridge = make_rom(platform, "Chain (Europe)", igdb_id=10, ss_id=20)
    last = make_rom(platform, "Chain (Japan)", ss_id=20)

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "rom_sibling_groups")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not sa.inspect(connection).has_table("rom_sibling_groups")
            migration.downgrade()

            migration.upgrade()
            migration.upgrade()

        groups = connection.execute(
            sa.text("SELECT rom_id, group_id FROM rom_sibling_groups")
        ).all()
        siblings = connection.execute(
            sa.text("SELECT sibling_rom_id FROM sibling_roms WHERE rom_id = :id"),
            {"id": first.id},
        ).all()

        assert _schema_of(connection, "rom_sibling_groups") == before
    assert dict(groups) == {
        first.id: first.id,
        bridge.id: first.id,
        last.id: first.id,
    }
    assert sorted(row[0] for row in siblings) == sorted([bridge.id, last.id])


def test_the_rom_file_title_ids_revision_reverses_and_replays():
    migration = _load_migration("0147_rom_file_title_ids.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "rom_files")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "rom_files", "converto_read_at")
            assert not has_column(connection, "rom_files", "title_id")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "rom_files") == before


def test_the_save_channels_revision_reverses_and_replays():
    migration = _load_migration("0161_save_channels.py")
    tables = ("saves", "states", "screenshots", "rom_files")
    created = (
        "channels",
        "snapshots",
        "snapshot_states",
        "snapshot_pins",
        "device_channel_sync",
    )

    with sync_engine.begin() as connection:
        before = {table: _schema_of(connection, table) for table in tables + created}
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            inspector = sa.inspect(connection)
            assert not any(inspector.has_table(table) for table in created)
            assert not has_column(connection, "saves", "identity_hash")
            assert not has_column(connection, "states", "emulator_version")
            assert not has_column(connection, "screenshots", "save_id")
            for column in (
                "raw_serial",
                "sigil_features",
                "n64_header",
                "n64_md5",
                "n64_md5_n64",
                "playlist_title_ids",
            ):
                assert not has_column(connection, "rom_files", column)

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        after = {table: _schema_of(connection, table) for table in tables + created}

    assert after == before


@pytest.mark.parametrize(
    "revision", ["0176_sigil_save_keys.py", "0182_sigil_cart_and_disc_fields.py"]
)
def test_a_sigil_column_revision_reverses_and_replays(revision: str):
    migration = _load_migration(revision)

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "rom_files")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            for column in migration.COLUMNS:
                assert not has_column(connection, "rom_files", column)

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "rom_files") == before


def test_the_client_token_enabled_revision_reverses_and_replays():
    migration = _load_migration("0177_client_tokens_enabled.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "client_tokens")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "client_tokens", "enabled")

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _schema_of(connection, "client_tokens") == before


def test_the_save_channels_revision_links_under_another_default_collation():
    """Channel tables created under another server default still link to devices and channels."""
    migration = _load_migration("0161_save_channels.py")

    with sync_engine.begin() as connection:
        if is_postgresql(connection):
            pytest.skip("PostgreSQL foreign keys ignore collation")
        device_collation = column_collation(connection, "devices", "id")
        default = connection.execute(
            sa.text(
                "SELECT DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA "
                "WHERE SCHEMA_NAME = DATABASE()"
            )
        ).scalar_one()
        other = (
            "utf8mb4_unicode_ci"
            if device_collation == "utf8mb4_general_ci"
            else "utf8mb4_general_ci"
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            connection.execute(sa.text(f"ALTER DATABASE COLLATE {other}"))
            try:
                migration.upgrade()
                snapshot_collation = column_collation(
                    connection, "snapshots", "origin_device_id"
                )
                sync_collation = column_collation(
                    connection, "device_channel_sync", "device_id"
                )
                # A native UUID column has no collation, so the set holds only None.
                channel_collations = {
                    column_collation(connection, table, column)
                    for table, column in (
                        ("channels", "id"),
                        ("snapshots", "channel_id"),
                        ("device_channel_sync", "channel_id"),
                        ("saves", "channel_id"),
                        ("states", "channel_id"),
                    )
                }
            finally:
                connection.execute(sa.text(f"ALTER DATABASE COLLATE {default}"))
                # Rebuild the tables under the default the rest of the suite expects.
                migration.downgrade()
                migration.upgrade()

    assert snapshot_collation == device_collation
    assert sync_collation == device_collation
    assert len(channel_collations) == 1


def test_the_save_channels_revision_files_slotted_saves_under_channels(
    rom: Rom, admin_user: User
):
    migration = _load_migration("0161_save_channels.py")
    db_rom_handler.add_rom_file(
        RomFile(rom_id=rom.id, file_name="game.sfc", file_path="p", file_size_bytes=8)
    )
    autosave = make_save(rom, admin_user, "a.srm", slot="autosave")
    tagged = make_save(rom, admin_user, "b.srm", slot="Run [2026-01-01_00-00-00]")
    recased = make_save(rom, admin_user, "d.srm", slot="run [2026-02-01_00-00-00]")
    backup = make_save(rom, admin_user, "c.srm", slot=None)
    with sync_engine.begin() as connection:
        connection.execute(sa.text("UPDATE saves SET channel_id = NULL"))
        connection.execute(sa.text("DELETE FROM channels"))

    def links(connection: sa.Connection) -> dict[int, str | None]:
        rows = connection.execute(
            sa.text(
                "SELECT s.id, c.label FROM saves s "
                "LEFT JOIN channels c ON c.id = s.channel_id"
            )
        )
        return dict(rows.all())

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            first = links(connection)
            migration.upgrade()
            channels: int = connection.execute(
                sa.text("SELECT COUNT(*) FROM channels")
            ).scalar_one()

        assert links(connection) == first

    run_label = first[tagged.id]
    assert run_label is not None and run_label.lower() == "run"
    assert first == {
        autosave.id: "default",
        tagged.id: run_label,
        recased.id: run_label,
        backup.id: None,
    }
    assert channels == 2


def test_the_age_limits_revision_reverses_replays_and_fills(platform: Platform):
    """0148 rates existing ROMs and keeps mirroring the rating into roms_facets."""
    migration = _load_migration("0148_rom_age_limits.py")
    min_age_index = _load_migration("0156_roms_platform_min_age_index.py")
    rated = make_rom(
        platform,
        "Rated",
        igdb_metadata={"age_ratings": [{"category": "PEGI", "rating": "16"}]},
    )
    unrated = make_rom(platform, "Unrated")

    def ages(connection: sa.Connection, table: str, key: str) -> dict[int, int | None]:
        rows = connection.execute(
            sa.text(
                f"SELECT {key}, min_age FROM {table} WHERE {key} IN (:a, :b)"
            ),  # nosec B608
            {"a": rated.id, "b": unrated.id},
        )
        return dict(rows.all())

    tables = ("roms", "roms_facets", "permission_groups", "users")
    with sync_engine.begin() as connection:
        before = {table: _schema_of(connection, table) for table in tables}
        with Operations.context(MigrationContext.configure(connection)):
            min_age_index.downgrade()
            migration.downgrade()
            assert not has_column(connection, "roms", "min_age")
            assert not has_column(connection, "users", "age_limit")
            migration.downgrade()

            migration.upgrade()
            migration.upgrade()
            min_age_index.upgrade()
            _load_migration(FACET_TRIGGERS_REVISION).upgrade()

        assert ages(connection, "roms", "id") == {rated.id: 16, unrated.id: None}
        assert ages(connection, "roms_facets", "rom_id") == {
            rated.id: 16,
            unrated.id: None,
        }
        assert {table: _schema_of(connection, table) for table in tables} == before

    # The rebuilt triggers still mirror a later write.
    db_rom_handler.update_rom(
        unrated.id,
        {"ss_metadata": {"age_ratings": [{"category": "PEGI", "rating": "7"}]}},
    )
    with sync_engine.connect() as connection:
        assert ages(connection, "roms_facets", "rom_id")[unrated.id] == 7


def test_the_release_types_revision_reverses_replays_and_fills(platform: Platform):
    """0168 types existing ROMs from their tags and mirrors them into roms_facets."""
    migration = _load_migration("0168_rom_release_types.py")
    hack = make_rom(platform, "Hack", tags=["Hack"], regions=["Unlicensed"])
    retail = make_rom(platform, "Retail", tags=["Rev 1"])
    # A manual list outlives the downgrade, and the replay has to keep honoring it.
    overridden = make_rom(
        platform,
        "Overridden",
        tags=["Hack"],
        manual_metadata={"release_types": ["randomizer"]},
    )

    def types(connection: sa.Connection, table: str, key: str) -> dict[int, Any]:
        rows = connection.execute(
            sa.text(
                f"SELECT {key}, release_types FROM {table} WHERE {key} IN (:a, :b, :c)"
            ),  # nosec B608
            {"a": hack.id, "b": retail.id, "c": overridden.id},
        )
        # PostgreSQL's driver decodes JSON itself; MariaDB's hands back text.
        return {
            rom_id: value if isinstance(value, list) else json.loads(value)
            for rom_id, value in rows
        }

    tables = ("roms", "roms_facets")
    with sync_engine.begin() as connection:
        before = {table: _schema_of(connection, table) for table in tables}
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", "release_types")
            assert not has_column(connection, "roms_facets", "release_types")
            migration.downgrade()

            migration.upgrade()
            migration.upgrade()
            _load_migration(FACET_TRIGGERS_REVISION).upgrade()

        expected = {
            hack.id: ["hack", "unlicensed"],
            retail.id: [],
            overridden.id: ["randomizer"],
        }
        assert types(connection, "roms", "id") == expected
        assert types(connection, "roms_facets", "rom_id") == expected
        assert {table: _schema_of(connection, table) for table in tables} == before

    # The rebuilt triggers still mirror a later write.
    db_rom_handler.update_rom(retail.id, {"tags": ["Proto"]})
    with sync_engine.connect() as connection:
        assert types(connection, "roms_facets", "rom_id")[retail.id] == ["prototype"]


def test_the_player_count_revision_reverses_and_replays(platform: Platform):
    """0164 leaves the player count NULL when no provider reports one, on `roms` and `roms_facets`."""
    migration = _load_migration("0164_player_count_unset.py")
    unrated = make_rom(platform, "Unrated")
    duo = make_rom(
        platform,
        "Duo",
        igdb_metadata={"player_count": "1"},
        gamelist_metadata={"player_count": "2"},
    )

    def counts(
        connection: sa.Connection, table: str, key: str
    ) -> dict[int, str | None]:
        column = "generated_player_count" if table == "roms" else "player_count"
        rows = connection.execute(
            sa.text(
                f"SELECT {key}, {column} FROM {table} WHERE {key} IN (:a, :b)"
            ),  # nosec B608
            {"a": unrated.id, "b": duo.id},
        )
        return dict(rows.all())

    with sync_engine.begin() as connection:
        before = _roms_schema(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert counts(connection, "roms", "id") == {unrated.id: "1", duo.id: "2"}
            assert counts(connection, "roms_facets", "rom_id")[unrated.id] == "1"

            migration.upgrade()
            migration.upgrade()

        for table, key in (("roms", "id"), ("roms_facets", "rom_id")):
            assert counts(connection, table, key) == {unrated.id: None, duo.id: "2"}
        assert _roms_schema(connection) == before


_GOG_FED_VALUES = {
    "generated_genres": ["Strategy"],
    "generated_developers": ["Bullfrog Productions"],
    "generated_franchises": ["Dungeon Keeper"],
    "generated_age_ratings": ["12"],
}


def _generated_values(connection: sa.Connection, rom_id: int) -> dict[str, Any]:
    columns = [*_GOG_FED_VALUES, "generated_first_release_date"]
    row = connection.execute(
        sa.text(f"SELECT {', '.join(columns)} FROM roms WHERE id = :id"),  # nosec B608
        {"id": rom_id},
    ).one()
    return {
        column: json.loads(value) if isinstance(value, str) else value
        for column, value in zip(columns, row, strict=True)
    }


def _facet_genres(connection: sa.Connection, rom_id: int) -> list[str]:
    value = connection.execute(
        sa.text("SELECT genres FROM roms_facets WHERE rom_id = :id"), {"id": rom_id}
    ).scalar_one()
    genres: list[str] = json.loads(value) if isinstance(value, str) else value
    return genres


def _virtual_collection_types(connection: sa.Connection, rom_id: int) -> set[str]:
    return set(
        connection.execute(
            sa.text("SELECT type FROM virtual_collection_roms WHERE rom_id = :id"),
            {"id": rom_id},
        ).scalars()
    )


def test_the_gog_revision_reverses_and_replays(platform: Platform):
    """0169 feeds GOG into the generated metadata, and its downgrade takes it out."""
    migration = _load_migration("0169_add_gog_metadata.py")
    rom = make_rom(
        platform,
        "Dungeon Keeper 2",
        gog_id=1207658959,
        gog_metadata={
            "genres": ["Strategy"],
            "developers": ["Bullfrog Productions"],
            "franchises": ["Dungeon Keeper"],
            "age_ratings": [{"category": "PEGI", "rating": "12"}],
            "first_release_date": 931305600,
        },
    )
    also_igdb = make_rom(
        platform,
        "Dungeon Keeper",
        gog_id=1207658934,
        gog_metadata={"age_ratings": [{"category": "PEGI", "rating": "16"}]},
        igdb_metadata={"age_ratings": [{"category": "PEGI", "rating": "7"}]},
    )

    def min_ages(
        connection: sa.Connection, table: str, key: str
    ) -> dict[int, int | None]:
        rows = connection.execute(
            sa.text(
                f"SELECT {key}, min_age FROM {table} WHERE {key} IN (:a, :b)"
            ),  # nosec B608
            {"a": rom.id, "b": also_igdb.id},
        )
        return dict(rows.all())

    with sync_engine.begin() as connection:
        assert min_ages(connection, "roms", "id") == {rom.id: 12, also_igdb.id: 16}
        assert _generated_values(connection, rom.id) == {
            **_GOG_FED_VALUES,
            "generated_first_release_date": 931305600000,
        }
        assert _facet_genres(connection, rom.id) == ["Strategy"]
        before = {
            table: _schema_of(connection, table) for table in ("roms", "roms_facets")
        }
        expressions_before = _generation_expressions(connection)

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", GOG_METADATA_COLUMN)
            assert all(
                GOG_METADATA_COLUMN not in expression
                for expression in _generation_expressions(connection).values()
            )
            # The triggers re-mirrored the row when its GOG data was cleared.
            assert _facet_genres(connection, rom.id) == []
            # Only the other providers' ratings set an age once GOG is gone.
            for table, key in (("roms", "id"), ("roms_facets", "rom_id")):
                assert min_ages(connection, table, key) == {
                    rom.id: None,
                    also_igdb.id: 7,
                }
            migration.downgrade()

            migration.upgrade()
            migration.upgrade()
            _load_migration(FACET_TRIGGERS_REVISION).upgrade()

        assert {
            table: _schema_of(connection, table) for table in ("roms", "roms_facets")
        } == before
        assert _generation_expressions(connection) == expressions_before

    # The rebuilt columns read GOG on a later write.
    db_rom_handler.update_rom(
        rom.id, {"gog_id": 1207658959, "gog_metadata": {"genres": ["Strategy"]}}
    )
    with sync_engine.connect() as connection:
        assert _generated_values(connection, rom.id)["generated_genres"] == ["Strategy"]
        assert _facet_genres(connection, rom.id) == ["Strategy"]


def test_the_gog_identity_keys_revision_groups_a_platforms_copies(
    platform: Platform, other_platform: Platform
):
    """0170 groups ROMs sharing a GOG product on one platform, and only there."""
    migration = _load_migration("0170_gog_identity_keys.py")
    installer = make_rom(platform, "Dungeon Keeper 2 (installer)", gog_id=1207658934)
    installed = make_rom(platform, "Dungeon Keeper 2 (installed)", gog_id=1207658934)
    elsewhere = make_rom(other_platform, "Dungeon Keeper 2", gog_id=1207658934)

    def gog_keys(connection: sa.Connection) -> set[int]:
        return set(
            connection.execute(
                sa.text("SELECT rom_id FROM rom_identity_keys WHERE provider = 9")
            ).scalars()
        )

    def groups(connection: sa.Connection) -> dict[int, int]:
        rows = connection.execute(
            sa.text("SELECT rom_id, group_id FROM rom_sibling_groups")
        ).all()
        ours = {installer.id, installed.id, elsewhere.id}
        return {rom_id: group_id for rom_id, group_id in rows if rom_id in ours}

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.downgrade()
            assert gog_keys(connection) == set()
            assert installer.id not in groups(connection)
            # The restored triggers write no GOG key.
            connection.execute(
                sa.text("UPDATE roms SET gog_id = 1 WHERE id = :id"),
                {"id": elsewhere.id},
            )
            assert gog_keys(connection) == set()

            migration.upgrade()
            migration.upgrade()
            _load_migration(IDENTITY_TRIGGERS_REVISION).upgrade()

        assert gog_keys(connection) == {installer.id, installed.id, elsewhere.id}
        assert groups(connection) == {
            installer.id: installer.id,
            installed.id: installer.id,
        }


@pytest.mark.parametrize(
    ("field", "provider"), [("demozoo_id", 10), ("pouet_id", 11), ("csdb_id", 12)]
)
def test_the_demoscene_identity_keys_revision_groups_a_platforms_copies(
    platform: Platform, other_platform: Platform, field: str, provider: int
):
    """0181 groups the ROMs of one platform that share a demoscene id other than 0."""
    migration = _load_migration(IDENTITY_TRIGGERS_REVISION)
    ids: dict[str, Any] = {field: 63}
    party = make_rom(platform, "Second Reality (party)", igdb_id=10, **ids)
    final = make_rom(platform, "Second Reality (final)", **ids)
    igdb_only = make_rom(platform, "Second Reality", igdb_id=10)
    elsewhere = make_rom(other_platform, "Second Reality", **ids)
    zero_ids: dict[str, Any] = {field: 0}
    blanks = [make_rom(platform, f"Unmatched {n}", **zero_ids) for n in range(2)]
    ours = {party.id, final.id, igdb_only.id, elsewhere.id, *(r.id for r in blanks)}

    def keyed_roms(connection: sa.Connection) -> set[int]:
        return set(
            connection.execute(
                sa.text("SELECT rom_id FROM rom_identity_keys WHERE provider = :code"),
                {"code": provider},
            ).scalars()
        )

    def groups(connection: sa.Connection) -> dict[int, int]:
        rows = connection.execute(
            sa.text("SELECT rom_id, group_id FROM rom_sibling_groups")
        ).all()
        return {rom_id: group_id for rom_id, group_id in rows if rom_id in ours}

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.downgrade()
            assert keyed_roms(connection) == set()
            # The IGDB pair keeps its group.
            assert groups(connection) == {party.id: party.id, igdb_only.id: party.id}
            # The restored triggers write no key for the field.
            connection.execute(
                sa.text(f"UPDATE roms SET {field} = 64 WHERE id = :id"),  # nosec B608
                {"id": elsewhere.id},
            )
            assert keyed_roms(connection) == set()

            migration.upgrade()
            migration.upgrade()

        assert keyed_roms(connection) == {party.id, final.id, elsewhere.id}
        assert groups(connection) == {
            party.id: party.id,
            final.id: party.id,
            igdb_only.id: party.id,
        }


def test_the_identity_key_triggers_run_before_the_search_triggers():
    """MySQL 8.4 can lose a full-text write followed by an ignored duplicate key."""
    with sync_engine.connect() as connection:
        if is_postgresql(connection):
            pytest.skip("PostgreSQL has no FULLTEXT index to lose a write from")
        order: dict[str, int] = dict(
            connection.execute(
                sa.text(
                    "SELECT trigger_name, action_order FROM information_schema.triggers "
                    "WHERE event_object_schema = DATABASE() "
                    "AND event_object_table = 'roms'"
                )
            ).all()
        )

    assert order["rom_identity_keys_ai"] < order["roms_search_after_insert"]
    assert order["rom_identity_keys_au"] < order["roms_search_after_update"]


def test_the_arcadedb_revision_downgrades_its_rows_back_out_of_the_facets(
    platform: Platform,
):
    """Rebuilding the chains fires no trigger, so the downgrade re-mirrors ADB rows."""
    migration = _load_migration("0171_arcadedb_metadata.py")
    rom = make_rom(platform, "Street Fighter II")
    db_rom_handler.update_rom(
        rom.id,
        {
            "arcadedb_id": "sf2ce",
            "arcadedb_metadata": {
                "genres": ["Fighter / Versus"],
                "franchises": ["Street Fighter"],
                "player_count": "1-2",
            },
        },
    )

    def mirrored(connection: sa.Connection) -> tuple[object, object, set[str]]:
        facets = connection.execute(
            sa.text("SELECT genres, player_count FROM roms_facets WHERE rom_id = :id"),
            {"id": rom.id},
        ).one()
        genres = facets.genres
        return (
            json.loads(genres) if isinstance(genres, str) else genres,
            facets.player_count,
            _virtual_collection_types(connection, rom.id),
        )

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        assert mirrored(connection) == (
            ["Fighter / Versus"],
            "1-2",
            {"genre", "franchise"},
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", "arcadedb_metadata")
            assert mirrored(connection) == ([], None, set())

            migration.upgrade()
            _load_migration(FACET_TRIGGERS_REVISION).upgrade()

        assert _schema_of(connection, "roms") == before


def test_the_ifdb_revision_downgrades_its_rows_back_out_of_the_facets(
    platform: Platform,
):
    """Rebuilding the chains fires no trigger, so the downgrade re-mirrors IFDB rows."""
    migration = _load_migration("0175_ifdb_metadata.py")
    rom = make_rom(platform, "Zork I")
    db_rom_handler.update_rom(
        rom.id,
        {
            "ifdb_id": "0dbnusxunq7fw5ro",
            "ifdb_metadata": {
                "genres": ["Cave crawl"],
                "franchises": ["Zork"],
                "developers": ["Marc Blank"],
            },
        },
    )

    def mirrored(connection: sa.Connection) -> tuple[object, object, set[str]]:
        facets = connection.execute(
            sa.text("SELECT genres, developers FROM roms_facets WHERE rom_id = :id"),
            {"id": rom.id},
        ).one()
        genres, developers = (
            json.loads(value) if isinstance(value, str) else value for value in facets
        )
        return genres, developers, _virtual_collection_types(connection, rom.id)

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        assert mirrored(connection) == (
            ["Cave crawl"],
            ["Marc Blank"],
            {"genre", "franchise", "developer"},
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", "ifdb_metadata")
            assert mirrored(connection) == ([], [], set())

            migration.upgrade()

        assert _schema_of(connection, "roms") == before


def test_the_genre_source_revision_downgrades_to_the_fixed_genre_order(
    platform: Platform,
):
    """Rebuilding the chain fires no trigger, so the downgrade re-mirrors the genres."""
    migration = _load_migration("0178_genre_source.py")
    rom = make_rom(
        platform,
        "1943",
        igdb_metadata={"genres": ["Shooter"]},
        ss_metadata={"genres": ["Shoot'em Up"]},
    )

    def genres(connection: sa.Connection) -> list[object]:
        values = connection.execute(
            sa.text(
                "SELECT r.generated_genres, f.genres FROM roms r "
                "JOIN roms_facets f ON f.rom_id = r.id WHERE r.id = :id"
            ),
            {"id": rom.id},
        ).one()
        return [json.loads(v) if isinstance(v, str) else v for v in values]

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        connection.execute(
            sa.text("UPDATE roms SET genre_source = 'ss_metadata' WHERE id = :id"),
            {"id": rom.id},
        )
        assert genres(connection) == [["Shoot'em Up"], ["Shoot'em Up"]]

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert not has_column(connection, "roms", GENRE_SOURCE_COLUMN)
            assert genres(connection) == [["Shooter"], ["Shooter"]]

            # A run that died after its ALTER left no view for the replay to find.
            connection.execute(sa.text("DROP VIEW roms_metadata"))
            migration.downgrade()
            assert sa.inspect(connection).has_table("roms_metadata")
            migration.upgrade()

        # A ROM no scan has ranked yet keeps the fixed order.
        assert genres(connection) == [["Shooter"], ["Shooter"]]
        assert _schema_of(connection, "roms") == before
        assert GENRE_SOURCE_COLUMN in _generation_expressions(connection)[GENRES_COLUMN]


def _slot_collations(connection: sa.Connection) -> dict[str, str | None]:
    inspector = sa.inspect(connection)
    collations = {}
    for table in ("saves", "deleted_assets"):
        [slot_type] = [
            column["type"]
            for column in inspector.get_columns(table)
            if column["name"] == "slot"
        ]
        assert isinstance(slot_type, sa.String)
        collations[table] = slot_type.collation
    return collations


def test_save_slots_are_compared_exactly():
    """Both slot columns match as sync negotiation pairs them in Python."""
    with sync_engine.connect() as connection:
        expected = exact_collation(connection)
        assert _slot_collations(connection) == {
            "saves": expected,
            "deleted_assets": expected,
        }


def test_the_exact_save_slots_revision_reverses_and_replays():
    migration = _load_migration("0138_exact_save_slots.py")

    with sync_engine.begin() as connection:
        exact = exact_collation(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            if exact is not None:
                assert _slot_collations(connection)["saves"] != exact

            migration.downgrade()
            migration.upgrade()
            migration.upgrade()

        assert _slot_collations(connection)["saves"] == exact


def test_the_exact_save_slots_revision_fixes_an_early_deleted_assets_table():
    """A deleted_assets slot left with the table's folding collation is made exact."""
    migration = _load_migration("0138_exact_save_slots.py")

    with sync_engine.begin() as connection:
        exact = exact_collation(connection)
        if exact is None:
            pytest.skip("PostgreSQL compares slots exactly already")
        with Operations.context(MigrationContext.configure(connection)) as op:
            op.alter_column(
                "deleted_assets",
                "slot",
                existing_type=sa.String(length=255),
                type_=sa.String(length=255),
                existing_nullable=False,
            )
            assert _slot_collations(connection)["deleted_assets"] != exact

            migration.upgrade()

        assert _slot_collations(connection)["deleted_assets"] == exact


def test_the_exact_save_slots_revision_rebuilds_no_table_already_exact():
    """A replay after a run that died partway skips the collations it finished."""
    migration = _load_migration("0138_exact_save_slots.py")
    statements: list[str] = []

    with sync_engine.begin() as connection:

        @sa.event.listens_for(connection, "before_cursor_execute")
        def _record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
            if re.match(r"ALTER TABLE \S+ MODIFY", statement.lstrip(), re.I):
                statements.append(statement)

        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    assert statements == []


def test_the_rom_similarity_revision_fills_in_a_missing_index():
    """0122 meets its own table on a replay, with only some of its indexes.

    Alembic issues those as their own statements after the table, so a run can
    die between them.
    """
    migration = _load_migration("0122_rom_similarity.py")
    name, _ = migration.INDEXES[0]

    with sync_engine.begin() as connection:
        before = _schema_of(connection, migration.TABLE)
        with Operations.context(MigrationContext.configure(connection)) as operations:
            # The other one backs a foreign key, which MariaDB will not let go.
            operations.drop_index(name, table_name=migration.TABLE)
            migration.upgrade()

        assert _schema_of(connection, migration.TABLE) == before


def test_the_memory_card_revision_replays_under_the_one_that_prunes_it():
    """0119 re-creates the index 0125 drops, so the pair has to replay together.

    A real upgrade always runs 0125 after 0119; this pins that the second pass
    still lands on the same schema.
    """
    with sync_engine.begin() as connection:
        before = _schema_of(connection, "memory_card_versions")
        _replay(connection, "0119_memory_cards.py")
        _replay(connection, "0125_drop_redundant_indexes.py")

        assert _schema_of(connection, "memory_card_versions") == before


def test_the_full_path_hash_migration_resumes_an_interrupted_run(rom: Rom):
    """0126 finishes a run that died right after its ADD COLUMN.

    That run leaves the column with no digest, no NOT NULL and neither index.
    """
    migration = _load_migration("0126_unique_rom_full_path.py")

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)) as operations:
            migration.downgrade()
            operations.add_column(
                "roms",
                sa.Column(
                    migration.COLUMN_NAME, sa.String(length=FULL_PATH_HASH_LENGTH)
                ),
            )
            migration.upgrade()

        columns, indexes = _schema_of(connection, "roms")
        digest: str = connection.execute(
            sa.text(
                f"SELECT {migration.COLUMN_NAME} FROM roms WHERE id = :rom_id"
            ),  # nosec B608
            {"rom_id": rom.id},
        ).scalar_one()

    assert not columns[migration.COLUMN_NAME]
    assert indexes[migration.UNIQUE_INDEX_NAME][1]
    assert not indexes[migration.LOOKUP_INDEX_NAME][1]
    assert digest == compute_full_path_hash(rom.fs_path, rom.fs_name)


def test_the_hltb_migration_resumes_an_interrupted_run():
    """0128 keeps the generated column it already added and builds its index."""
    migration = _load_migration("0128_hltb_main_story_column.py")

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)) as operations:
            operations.drop_index(migration.INDEX_NAME, table_name="roms")
            migration.upgrade()

        _, indexes = _schema_of(connection, "roms")

    assert migration.INDEX_NAME in indexes


def test_has_column_reflects_the_migrated_schema():
    """The guard every replayed column add is skipped by."""
    with sync_engine.connect() as connection:
        assert has_column(connection, "roms", "generated_publishers")
        assert not has_column(connection, "roms", "no_such_column")


def _roms_alters(connection: sa.Connection) -> list[str]:
    """Record every ALTER TABLE roms the connection issues from here on."""
    statements: list[str] = []

    @sa.event.listens_for(connection, "before_cursor_execute")
    def _record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if re.match(r"ALTER TABLE roms\b", statement.lstrip(), re.IGNORECASE):
            statements.append(statement)

    return statements


def _generation_expressions(connection: sa.Connection) -> dict[str, str]:
    """The expression behind every generated column on `roms`."""
    return {
        column["name"]: column["computed"]["sqltext"]
        for column in sa.inspect(connection).get_columns("roms")
        if column.get("computed")
    }


def test_the_roms_columns_helper_leaves_a_migrated_table_alone():
    """Every revision calls it, so all but the first must cost nothing."""
    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before
        assert alters == []


def test_the_roms_columns_helper_adds_every_missing_column_at_once():
    """A stored and a generated column missing together cost one table copy."""
    hltb = _load_migration("0128_hltb_main_story_column.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        with Operations.context(MigrationContext.configure(connection)) as operations:
            operations.drop_index(hltb.INDEX_NAME, table_name="roms")
            operations.drop_column("roms", "upc")
            operations.drop_column("roms", HLTB_MAIN_STORY_COLUMN)
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)
        # 0128 owns the index, so its replay finishes the schema.
        _replay(connection, "0128_hltb_main_story_column.py")

        assert _schema_of(connection, "roms") == before
        assert len(alters) == 1


def test_the_roms_columns_helper_rebuilds_a_narrowed_sort_index():
    """PostgreSQL drops a `_sort` index with its column; MariaDB narrows it."""
    # `roms_metadata` does not project this one, so PostgreSQL lets it go
    # without the view being dropped first.
    column = HLTB_MAIN_STORY_COLUMN
    spanned = (rom_unset_flag_column(column), column, "id")

    with sync_engine.begin() as connection:
        connection.execute(sa.text(f"ALTER TABLE roms DROP COLUMN {column}"))
        assert _schema_of(connection, "roms")[1].get(rom_sort_index_name(column)) != (
            spanned,
            False,
        )

        ensure_roms_columns(connection)
        # 0128 owns the value column's own index, so its replay finishes the schema.
        _replay(connection, "0128_hltb_main_story_column.py")

        assert _schema_of(connection, "roms")[1][rom_sort_index_name(column)] == (
            spanned,
            False,
        )


def test_the_roms_columns_helper_restores_the_titles_column():
    """The titles column, which `roms_search` copies, comes back with the others."""
    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        connection.execute(
            sa.text(f"ALTER TABLE roms DROP COLUMN {SEARCH_TITLES_COLUMN}")
        )

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before


def test_dropping_the_roms_columns_takes_the_sort_indexes_with_them():
    """A descending sort index reads an inherited column, so nothing else drops it."""
    # Those indexes are PostgreSQL's alone, and only its DDL rolls back, which
    # is what keeps this teardown out of the schema the other tests share.
    with sync_engine.connect() as connection:
        if not is_postgresql(connection):
            pytest.skip("descending sort indexes are PostgreSQL-only")

        transaction = connection.begin()
        try:
            descending = {
                rom_desc_index_name(column) for column in SORTABLE_NULLABLE_ROM_COLUMNS
            }
            assert descending <= set(_schema_of(connection, "roms")[1])

            drop_roms_columns(connection)

            assert descending & set(_schema_of(connection, "roms")[1]) == set()
        finally:
            transaction.rollback()


def test_the_roms_columns_helper_redefines_a_column_that_predates_steam():
    """0123 taught the metadata chains to read Steam; an older table is rebuilt."""
    with sync_engine.begin() as connection:
        pg = is_postgresql(connection)
        before = _schema_of(connection, "roms")
        genres = next(
            column
            for column in store_fed_columns(pg, with_steam=False)
            if column.name == "generated_genres"
        )
        rebuild_generated_columns(
            connection,
            add=[genres],
            drop=[],
            view_columns=ROMS_METADATA_VIEW_COLUMNS,
        )
        assert (
            STEAM_METADATA_COLUMN
            not in _generation_expressions(connection)["generated_genres"]
        )
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before
        assert len(alters) == 1
        expressions = _generation_expressions(connection)
        for column in STORE_FED_COLUMNS:
            assert STEAM_METADATA_COLUMN in expressions[column]
        assert sa.inspect(connection).has_table("roms_metadata")


def test_the_roms_columns_helper_redefines_a_column_that_predates_gog():
    """0169 taught the metadata chains to read GOG; an older table is rebuilt."""
    with sync_engine.begin() as connection:
        pg = is_postgresql(connection)
        before = _schema_of(connection, "roms")
        rebuild_generated_columns(
            connection,
            add=[
                *store_fed_columns(pg, with_steam=True, with_gog=False),
                *gog_fed_columns(pg, with_gog=False),
            ],
            drop=[],
            view_columns=ROMS_METADATA_VIEW_COLUMNS,
        )
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before
        assert len(alters) == 1
        expressions = _generation_expressions(connection)
        for column in provider_fed_columns(pg, current=True):
            assert (GOG_METADATA_COLUMN in column.expression) == (
                GOG_METADATA_COLUMN in expressions[column.name]
            )
        for name in GOG_ONLY_FED_COLUMNS:
            assert GOG_METADATA_COLUMN in expressions[name]
        assert sa.inspect(connection).has_table("roms_metadata")


def test_the_roms_columns_helper_redefines_a_column_that_predates_arcadedb():
    """0171 taught the metadata chains to read Arcade Database; an older table is rebuilt."""
    with sync_engine.begin() as connection:
        pg = is_postgresql(connection)
        before = _schema_of(connection, "roms")
        rebuild_generated_columns(
            connection,
            add=arcadedb_fed_columns(pg, with_arcadedb=False),
            drop=[],
            view_columns=ROMS_METADATA_VIEW_COLUMNS,
        )
        expressions = _generation_expressions(connection)
        for column in ARCADEDB_FED_COLUMNS:
            assert ARCADEDB_METADATA_COLUMN not in expressions[column]
            assert column not in STORE_FED_COLUMNS or (
                STEAM_METADATA_COLUMN in expressions[column]
            )
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before
        assert len(alters) == 1
        expressions = _generation_expressions(connection)
        for column in ARCADEDB_FED_COLUMNS:
            assert ARCADEDB_METADATA_COLUMN in expressions[column]
        assert sa.inspect(connection).has_table("roms_metadata")


def test_the_roms_columns_helper_redefines_a_column_that_predates_ifdb():
    """0175 taught the metadata chains to read IFDB; an older table is rebuilt."""
    with sync_engine.begin() as connection:
        pg = is_postgresql(connection)
        before = _schema_of(connection, "roms")
        rebuild_generated_columns(
            connection,
            add=ifdb_fed_columns(pg, with_ifdb=False),
            drop=[],
            view_columns=ROMS_METADATA_VIEW_COLUMNS,
        )
        expressions = _generation_expressions(connection)
        for column in IFDB_FED_COLUMNS:
            assert IFDB_METADATA_COLUMN not in expressions[column]
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert _schema_of(connection, "roms") == before
        assert len(alters) == 1
        expressions = _generation_expressions(connection)
        for column in IFDB_FED_COLUMNS:
            assert IFDB_METADATA_COLUMN in expressions[column]
        assert sa.inspect(connection).has_table("roms_metadata")


def _roms_schema(
    connection: sa.Connection,
) -> tuple[TableSchema, dict[str, str], list[str]]:
    """`_schema_of` plus every generated expression and what the view projects."""
    view = sa.inspect(connection).get_columns("roms_metadata")
    return (
        _schema_of(connection, "roms"),
        _generation_expressions(connection),
        [column["name"] for column in view],
    )


def test_the_first_roms_columns_revision_downgrades_to_the_schema_it_found():
    """0108 adds every later revision's column, so alone it has to take them all back."""
    migration = _load_migration("0126_unique_rom_full_path.py")

    alembic.config.main(argv=["downgrade", "0107_roms_dedup_cover_index"])
    try:
        with sync_engine.connect() as connection:
            before = _roms_schema(connection)

        alembic.config.main(argv=["upgrade", "0108_roms_primary_region"])
        # 0126 creates this before it is stamped, so a run that died right
        # after leaves it for the downgrade to meet.
        with sync_engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)) as ops:
                ops.create_index(
                    migration.UNIQUE_INDEX_NAME,
                    "roms",
                    ["platform_id", FULL_PATH_HASH_COLUMN],
                    unique=True,
                )
        alembic.config.main(argv=["downgrade", "0107_roms_dedup_cover_index"])

        with sync_engine.connect() as connection:
            after = _roms_schema(connection)
    finally:
        alembic.config.main(argv=["upgrade", "head"])

    assert after == before


def test_the_roms_columns_helper_puts_back_a_view_a_run_lost():
    """A run that died between the ALTER and the CREATE VIEW replays to the view."""
    with sync_engine.begin() as connection:
        connection.execute(sa.text("DROP VIEW roms_metadata"))
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert sa.inspect(connection).has_table("roms_metadata")
        assert alters == []


def test_the_roms_columns_helper_drops_a_digest_default_a_run_left_behind():
    """MariaDB fills the digest through a DEFAULT the run removes right after."""
    with sync_engine.begin() as connection:
        if not is_mariadb(connection):
            pytest.skip("only MariaDB gives the column a default")
        connection.execute(
            sa.text(
                f"ALTER TABLE roms ALTER COLUMN {FULL_PATH_HASH_COLUMN} SET DEFAULT ''"
            )
        )
        assert has_server_default(connection, FULL_PATH_HASH_COLUMN)
        alters = _roms_alters(connection)

        ensure_roms_columns(connection)

        assert not has_server_default(connection, FULL_PATH_HASH_COLUMN)
        assert len(alters) == 1


def test_the_roms_columns_helper_fills_the_full_path_digest_where_it_can(rom: Rom):
    """MariaDB gets the digest in the same copy; the others leave it to 0126."""
    migration = _load_migration("0126_unique_rom_full_path.py")

    with sync_engine.begin() as connection:
        before = _schema_of(connection, "roms")
        with Operations.context(MigrationContext.configure(connection)) as operations:
            operations.drop_index(migration.UNIQUE_INDEX_NAME, table_name="roms")
            operations.drop_column("roms", FULL_PATH_HASH_COLUMN)

            ensure_roms_columns(connection)

            columns, _ = _schema_of(connection, "roms")
            assert columns[FULL_PATH_HASH_COLUMN] is not is_mariadb(connection)
            assert not has_server_default(connection, FULL_PATH_HASH_COLUMN)
            if is_mariadb(connection):
                digest: str = connection.execute(
                    sa.text(
                        f"SELECT {FULL_PATH_HASH_COLUMN} FROM roms WHERE id = :rom_id"  # nosec B608
                    ),
                    {"rom_id": rom.id},
                ).scalar_one()
                assert digest == compute_full_path_hash(rom.fs_path, rom.fs_name)

            migration.upgrade()

        assert _schema_of(connection, "roms") == before


@pytest.mark.parametrize(
    "drop_column",
    [False, True],
    ids=["died before the index", "died before the column"],
)
def test_the_state_disc_file_migration_resumes_an_interrupted_run(drop_column: bool):
    """0121 completes whatever a run that died partway left behind.

    Nothing else in the schema references these, so the interrupted states can
    be built for real: the foreign key and index missing, or all three.
    """
    migration = _load_migration("0121_state_disc_file.py")

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)) as operations:
            # The foreign key goes first: MariaDB refuses to drop a column it
            # still needs, and an index it still sits on.
            operations.drop_constraint(
                "fk_states_disc_file_id", "states", type_="foreignkey"
            )
            operations.drop_index("ix_states_disc_file_id", table_name="states")
            if drop_column:
                operations.drop_column("states", "disc_file_id")

            migration.upgrade()

        inspector = sa.inspect(connection)
        columns = {column["name"] for column in inspector.get_columns("states")}
        index = inspector.has_index("states", "ix_states_disc_file_id")
        foreign_keys = {key["name"] for key in inspector.get_foreign_keys("states")}

    assert "disc_file_id" in columns
    assert index
    assert "fk_states_disc_file_id" in foreign_keys


def _is_system_sql(connection: sa.Connection) -> str:
    # Before 0137 the seeded groups are flagged by `is_system`, after it by a key.
    if has_column(connection, "permission_groups", "system_key"):
        return "system_key IS NOT NULL"
    return "is_system"


def _system_groups(connection: sa.Connection) -> dict[str, str]:
    rows = connection.execute(
        sa.text(
            "SELECT name, description FROM permission_groups "
            f"WHERE {_is_system_sql(connection)}"
        )
    )
    return {name: description for name, description in rows}


def _system_keys(connection: sa.Connection) -> dict[str, str]:
    rows = connection.execute(
        sa.text(
            "SELECT system_key, name FROM permission_groups "
            "WHERE system_key IS NOT NULL"
        )
    )
    return {key: name for key, name in rows}


GROUP_RENAME = _load_migration("0137_rename_system_groups.py")


def _upgrade_group_rename(connection: sa.Connection) -> None:
    # MariaDB commits the column DDL implicitly, so tests restore head by hand
    # rather than rolling back.
    with Operations.context(MigrationContext.configure(connection)):
        GROUP_RENAME.upgrade()
    connection.commit()


def test_the_group_rename_round_trips_the_seeded_groups():
    with sync_engine.connect() as connection:
        renamed = _system_groups(connection)
        try:
            with Operations.context(MigrationContext.configure(connection)):
                GROUP_RENAME.downgrade()
            legacy = _system_groups(connection)
        finally:
            _upgrade_group_rename(connection)
        replayed = _system_groups(connection)
        keys = _system_keys(connection)
        flag_dropped = not has_column(connection, "permission_groups", "is_system")

    assert set(renamed) == {"Viewer", "Editor"}
    assert set(legacy) == {"Viewer (legacy)", "Editor (legacy)"}
    assert "pre-upgrade" in legacy["Viewer (legacy)"]
    assert replayed == renamed
    assert keys == {"viewer": "Viewer", "editor": "Editor"}
    assert flag_dropped


def test_the_group_rename_leaves_admin_changes_alone():
    """A taken name skips that group, and an edited description survives."""
    with sync_engine.connect() as connection:
        try:
            with Operations.context(MigrationContext.configure(connection)):
                GROUP_RENAME.downgrade()
            legacy = _system_groups(connection)
            connection.execute(
                sa.text(
                    "INSERT INTO permission_groups "
                    "(name, description, is_default, is_system, created_at, updated_at) "
                    "VALUES ('Viewer', '', false, false, "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            connection.execute(
                sa.text(
                    "UPDATE permission_groups SET description = 'Custom' "
                    "WHERE name = 'Editor (legacy)'"
                )
            )
            _upgrade_group_rename(connection)
            groups = _system_groups(connection)
            keys = _system_keys(connection)
        finally:
            _, _, _, _, editor_description = GROUP_RENAME.RENAMES[1]
            connection.execute(
                sa.text(
                    "DELETE FROM permission_groups "
                    f"WHERE name = 'Viewer' AND NOT ({_is_system_sql(connection)})"
                )
            )
            connection.execute(
                sa.text(
                    "UPDATE permission_groups SET description = :description "
                    f"WHERE {_is_system_sql(connection)} AND description = 'Custom'"
                ),
                {"description": editor_description},
            )
            _upgrade_group_rename(connection)

    assert groups == {
        "Viewer (legacy)": legacy["Viewer (legacy)"],
        "Editor": "Custom",
    }
    assert keys == {"viewer": "Viewer (legacy)", "editor": "Editor"}


def test_the_sibling_platform_names_revision_renames_only_the_stale_name():
    migration = _load_migration("0143_sibling_platform_names.py")
    for name, slug, fs_slug in (
        ("Commodore 64", "c128", "c128"),
        ("Videopac G7000", "videopac-g7400", "videopac-g7400"),
        ("Commodore 64", "c64", "c64"),
        ("C128 (custom)", "c128", "c128-custom"),
    ):
        make_platform(slug, name=name, fs_slug=fs_slug)

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        names = set(
            connection.execute(sa.text("SELECT fs_slug, name FROM platforms")).all()
        )

    assert names == {
        ("c128", "Commodore 128"),
        ("videopac-g7400", "Videopac+ G7400"),
        ("c64", "Commodore 64"),
        ("c128-custom", "C128 (custom)"),
    }


def test_the_retired_arcade_slugs_revision_moves_boards_to_arcade_and_back():
    migration = _load_migration("0155_retired_arcade_slugs.py")
    for slug, fs_slug in (
        ("cps2", "cps2"),
        ("CPS3", "CPS3"),
        ("system16", "sega16"),
        ("arcade", "arcade"),
        ("snes", "snes"),
    ):
        make_platform(slug, fs_slug=fs_slug)

    def slugs(connection: sa.Connection) -> set[tuple[str, str]]:
        return set(connection.execute(sa.text("SELECT fs_slug, slug FROM platforms")))

    with sync_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            upgraded = slugs(connection)
            migration.downgrade()
            downgraded = slugs(connection)

    assert upgraded == {
        ("cps2", "arcade"),
        ("CPS3", "arcade"),
        ("sega16", "arcade"),
        ("arcade", "arcade"),
        ("snes", "snes"),
    }
    assert downgraded == {
        ("cps2", "cps2"),
        ("CPS3", "cps3"),
        ("sega16", "arcade"),
        ("arcade", "arcade"),
        ("snes", "snes"),
    }


_GROUPS = sa.table(
    "permission_groups",
    sa.column("id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("description", sa.String),
    sa.column("is_default", sa.Boolean),
    sa.column("hide_unrated_roms", sa.Boolean),
)
_GRANTS = sa.table(
    "permission_group_grants",
    sa.column("group_id", sa.Integer),
    sa.column("entity", sa.String),
    sa.column("action", sa.String),
    sa.column("own_only", sa.Boolean),
)
_OVERRIDES = sa.table(
    "user_permission_overrides",
    sa.column("user_id", sa.Integer),
    sa.column("entity", sa.String),
    sa.column("action", sa.String),
    sa.column("granted", sa.Boolean),
    sa.column("own_only", sa.Boolean),
)


_PLAY_ENTITIES = ("streaming", "emulation")


def _play_grants(connection: sa.Connection) -> set[tuple[int, str, str, bool]]:
    return {
        (row.group_id, row.entity, row.action, bool(row.own_only))
        for row in connection.execute(
            sa.select(
                _GRANTS.c.group_id,
                _GRANTS.c.entity,
                _GRANTS.c.action,
                _GRANTS.c.own_only,
            ).where(_GRANTS.c.entity.in_(_PLAY_ENTITIES))
        )
    }


def _play_overrides(connection: sa.Connection) -> int:
    return connection.execute(
        sa.select(sa.func.count())
        .select_from(_OVERRIDES)
        .where(_OVERRIDES.c.entity.in_(_PLAY_ENTITIES))
    ).scalar_one()


def test_the_play_permissions_revision_backfills_reverses_and_replays(
    admin_user: User,
):
    """0153 grants streaming and emulation to every existing group and downgrades cleanly."""
    migration = _load_migration("0153_play_permissions.py")

    with sync_engine.begin() as connection:
        connection.execute(
            _GROUPS.insert().values(
                name="Locked down",
                description="",
                is_default=False,
                hide_unrated_roms=False,
            )
        )
        connection.execute(
            _OVERRIDES.insert(),
            [
                {
                    "user_id": admin_user.id,
                    "entity": entity,
                    "action": "write",
                    "granted": False,
                    "own_only": False,
                }
                for entity in _PLAY_ENTITIES
            ],
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.downgrade()
            assert _play_grants(connection) == set()
            assert _play_overrides(connection) == 0

            migration.upgrade()
            migration.upgrade()

        group_ids: set[int] = set(connection.execute(sa.select(_GROUPS.c.id)).scalars())
        assert len(group_ids) >= 3
        assert _play_grants(connection) == {
            (group_id, entity, action, False)
            for group_id in group_ids
            for entity in _PLAY_ENTITIES
            for action in ("read", "write")
        }
        connection.execute(_GROUPS.delete().where(_GROUPS.c.name == "Locked down"))


def test_the_ownerless_own_only_revision_keeps_each_rows_access(admin_user: User):
    """0154 rewrites own_only on owner-less entities to the access it gave."""
    migration = _load_migration("0154_ownerless_own_only.py")

    with sync_engine.begin() as connection:
        connection.execute(
            _GROUPS.insert().values(
                name="Legacy own",
                description="",
                is_default=False,
                hide_unrated_roms=False,
            )
        )
        group_id: int = connection.execute(
            sa.select(_GROUPS.c.id).where(_GROUPS.c.name == "Legacy own")
        ).scalar_one()
        connection.execute(
            _GRANTS.insert(),
            [
                {"group_id": group_id, "entity": e, "action": a, "own_only": True}
                for e, a in (
                    ("users", "write"),
                    ("users", "delete"),
                    ("collections", "delete"),
                )
            ],
        )
        connection.execute(
            _OVERRIDES.insert(),
            [
                {
                    "user_id": admin_user.id,
                    "entity": e,
                    "action": a,
                    "granted": granted,
                    "own_only": True,
                }
                for e, a, granted in (
                    ("tasks", "write", True),
                    ("tasks", "delete", True),
                    ("logs", "read", False),
                    ("devices", "write", True),
                )
            ],
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()

        grants = {
            (row.entity, row.action, bool(row.own_only))
            for row in connection.execute(
                sa.select(_GRANTS).where(_GRANTS.c.group_id == group_id)
            )
        }
        overrides = {
            (row.entity, row.action, bool(row.granted), bool(row.own_only))
            for row in connection.execute(
                sa.select(_OVERRIDES).where(_OVERRIDES.c.user_id == admin_user.id)
            )
        }
        connection.execute(_GROUPS.delete().where(_GROUPS.c.id == group_id))
        connection.execute(
            _OVERRIDES.delete().where(_OVERRIDES.c.user_id == admin_user.id)
        )

    assert grants == {("users", "write", False), ("collections", "delete", True)}
    assert overrides == {
        ("tasks", "write", True, False),
        ("tasks", "delete", False, False),
        ("logs", "read", False, False),
        ("devices", "write", True, True),
    }


def test_the_custom_sort_key_revision_flags_keys_no_name_derives(
    platform: Platform,
):
    """0157 marks a key custom when the legacy rule would not derive it."""
    migration = _load_migration("0157_rom_custom_sort_key_flag.py")
    derived = make_rom(platform, "Die Hard Arcade")
    english = make_rom(platform, "Die Siedler")
    custom = make_rom(platform, "Le Mans 24 Hours")

    with sync_engine.begin() as connection:
        connection.execute(
            sa.text("UPDATE roms SET name_sort_key = :key WHERE id = :id"),
            [
                # Derived by the multilingual rule, and by 0084's English one.
                {"id": derived.id, "key": "hard arcade"},
                {"id": english.id, "key": "die siedler"},
                {"id": custom.id, "key": "mans le 000000000024 hours"},
            ],
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()

        flags: dict[int, bool] = dict(
            connection.execute(
                sa.text(
                    "SELECT id, name_sort_key_custom FROM roms WHERE id IN (:a, :b, :c)"
                ),
                {"a": derived.id, "b": english.id, "c": custom.id},
            ).all()
        )
    assert not flags[derived.id]
    assert not flags[english.id]
    assert flags[custom.id]


def test_the_sort_key_backfill_keeps_its_original_rule(mocker):
    """0084 fills keys the way it always has, whatever the configured articles."""
    migration = _load_migration("0084_add_roms_search_index.py")
    mocker.patch.object(cm.config, "SORT_ARTICLES", ["der", "die", "das"])

    assert migration._sort_key("Die Hard Arcade") == "die hard arcade"
    assert (
        migration._sort_key("The Legend of Zelda 2") == "legend of zelda 000000000002"
    )


BACKEND = Path(__file__).parents[1]

type Migrate = Callable[[str], None]


@pytest.fixture
def scratch_database() -> Iterator[sa.Engine]:
    """An empty database for running old migrations against old data."""
    url = get_db_url()
    name = f"{url.database}_s"
    server = sa.create_engine(url, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
    quoted = server.dialect.identifier_preparer.quote(name)
    force = " WITH (FORCE)" if server.dialect.name == "postgresql" else ""
    drop = sa.text(f"DROP DATABASE IF EXISTS {quoted}{force}")
    with server.connect() as conn:
        conn.execute(drop)
        conn.execute(sa.text(f"CREATE DATABASE {quoted}"))
    engine = sa.create_engine(url.set(database=name), poolclass=sa.NullPool)
    yield engine
    with server.connect() as conn:
        conn.execute(drop)


@pytest.fixture
def migrate(scratch_database: sa.Engine, tmp_path: Path) -> Migrate:
    environment = os.environ | {
        "DB_NAME": str(scratch_database.url.database),
        "ROMM_BASE_PATH": str(tmp_path),
    }

    def to(revision: str) -> None:
        run = subprocess.run(  # nosec B603
            [sys.executable, "-m", "alembic", "upgrade", revision],
            cwd=BACKEND,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert run.returncode == 0, run.stderr[-3000:]

    return to


def _required_value(column: sa.Column[Any]) -> Any:
    match column.type:
        case sa.Enum(enums=[first, *_]):
            return first
        case sa.Boolean():
            return False
        case sa.Integer() | sa.Numeric():
            return 0
        case sa.JSON():
            return []
        case _:
            return ""


def _insert(database: sa.Engine, table_name: str, /, **values: Any) -> None:
    table = sa.Table(table_name, sa.MetaData(), autoload_with=database)
    for column in table.columns:
        required = not column.nullable and column.server_default is None
        if required and not column.primary_key and column.name not in values:
            values[column.name] = _required_value(column)
        # MariaDB reports a JSON column as text, so the value is encoded here.
        value = values.get(column.name)
        if isinstance(value, list | dict) and not isinstance(column.type, sa.JSON):
            values[column.name] = json.dumps(value)
    with database.begin() as conn:
        conn.execute(sa.insert(table).values(values))


def _rows(database: sa.Engine, query: str) -> list[tuple[Any, ...]]:
    with database.connect() as conn:
        return [tuple(row) for row in conn.execute(sa.text(query))]


@pytest.fixture
def duplicates(scratch_database: sa.Engine, migrate: Migrate) -> sa.Engine:
    """A database at 0090 with one user, and one file listed as ROMs 1 and 2."""
    migrate("0090_roms_sibling_cover_index")
    _insert(scratch_database, "users", username="ada")
    _insert(scratch_database, "platforms", slug="p", fs_slug="p", name="p")
    for _ in range(2):
        _insert(
            scratch_database, "roms", platform_id=1, fs_path="roms/p", fs_name="x.zip"
        )
    return scratch_database


@pytest.mark.parametrize(
    ("kept", "other"),
    [("Boss", "Boss"), ("Boss", "boss "), ("Café", "Cafe"), ("Boss", "Boss (2)")],
)
def test_merging_duplicate_roms_keeps_both_notes(
    duplicates: sa.Engine, migrate: Migrate, kept: str, other: str
) -> None:
    for rom_id, title in ((1, kept), (2, other)):
        note = {"rom_id": rom_id, "user_id": 1, "title": title}
        _insert(duplicates, "rom_notes", content=f"note {rom_id}", **note)

    migrate("0091_unique_platform_fs_name")

    notes = _rows(duplicates, "SELECT rom_id, content FROM rom_notes ORDER BY content")
    assert notes == [(1, "note 1"), (1, "note 2")]


def test_merging_duplicate_roms_hides_only_what_was_hidden_twice(
    duplicates: sa.Engine, migrate: Migrate
) -> None:
    for name in ("bob", "cyd", "dee"):
        _insert(duplicates, "users", username=name, email=name)
    hidden = [(1, 2, True), (2, 1, True), (2, 2, False), (3, 1, False), (3, 2, True)]
    hidden += [(4, 1, True), (4, 2, True)]
    for user_id, rom_id, flag in hidden:
        row = {"user_id": user_id, "rom_id": rom_id, "hidden": flag}
        _insert(duplicates, "rom_user", **row)

    migrate("0091_unique_platform_fs_name")

    merged = _rows(duplicates, "SELECT user_id, rom_id, hidden FROM rom_user")
    assert sorted((user, rom, bool(flag)) for user, rom, flag in merged) == [
        (1, 1, False),
        (2, 1, False),
        (3, 1, False),
        (4, 1, True),
    ]


def test_merging_duplicate_roms_keeps_private_tags_private(
    duplicates: sa.Engine, migrate: Migrate
) -> None:
    private = {"is_public": False, "tags": ["secret"]}
    public = {"is_public": True, "tags": None}
    for rom_id, row in ((1, private), (2, public)):
        day = datetime(2024, rom_id, 1)
        note = {"rom_id": rom_id, "user_id": 1, "title": "Boss", "content": "same"}
        _insert(duplicates, "rom_notes", updated_at=day, **note, **row)

    migrate("0091_unique_platform_fs_name")

    [(is_public, tags)] = _rows(duplicates, "SELECT is_public, tags FROM rom_notes")
    assert is_public and "secret" not in str(tags)


def test_merging_duplicate_roms_combines_what_a_user_set(
    duplicates: sa.Engine, migrate: Migrate
) -> None:
    older = {"rating": 7, "backlogged": True, "note_raw_markdown": "secret"}
    newer = {"note_is_public": True, "note_raw_markdown": ""}
    for rom_id, row in ((1, older), (2, newer)):
        day = datetime(2024, rom_id, 1)
        _insert(duplicates, "rom_user", rom_id=rom_id, user_id=1, updated_at=day, **row)
    _insert(duplicates, "saves", rom_id=2, user_id=1, file_name="x.sav")

    migrate("0091_unique_platform_fs_name")

    merged = _rows(
        duplicates,
        "SELECT rom_id, rating, backlogged, note_raw_markdown FROM rom_user",
    )
    assert [(rom, rating, bool(b), note) for rom, rating, b, note in merged] == [
        (1, 7, True, "")
    ], "a private note must not turn public"
    assert _rows(duplicates, "SELECT rom_id FROM saves") == [(1,)]


def test_file_lists_with_missing_details_are_carried_over(
    scratch_database: sa.Engine, migrate: Migrate
) -> None:
    migrate("0032_longer_fs_fields")
    _insert(scratch_database, "platforms", slug="p", fs_slug="p", name="p")
    files = [
        {"filename": "a.bin", "size": 5, "last_modified": None},
        {"filename": "b.bin", "size": None},
        {"filename": None, "size": 1},
    ]
    _insert(scratch_database, "roms", platform_id=1, files=files)
    migrate("0033_rom_file_and_hashes")

    query = "SELECT file_name, file_size_bytes, last_modified FROM rom_files ORDER BY 1"
    assert _rows(scratch_database, query) == [("a.bin", 5, None), ("b.bin", 0, None)]


def test_saves_sharing_a_folder_each_follow_their_rom(
    scratch_database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0039_add_retro_achievements")
    _insert(scratch_database, "users", username="ada")
    _insert(scratch_database, "platforms", slug="p", fs_slug="p", name="p")
    for number in (1, 2):
        name = f"{number}.zip"
        _insert(scratch_database, "roms", platform_id=1, fs_path="roms/p", fs_name=name)
    shared = "users/u/saves/p/emu"
    folder = tmp_path / "assets" / shared
    folder.mkdir(parents=True)
    owners = [
        (1, "one"),
        (2, "two"),
        (1, "both"),
        (2, "both"),
        (2, "both"),
        (2, "gone"),
    ]
    for rom_id, name in owners:
        save = {"rom_id": rom_id, "user_id": 1, "file_name": name, "emulator": "emu"}
        _insert(scratch_database, "saves", file_path=shared, **save)
        if name != "gone":
            (folder / name).write_text(name)

    migrate("0040_migrate_assets_paths")

    query = "SELECT rom_id, file_name, file_path FROM saves ORDER BY id"
    stored = _rows(scratch_database, query)
    assert stored == [
        (rom_id, name, f"users/u/saves/p/{rom_id}/emu") for rom_id, name in owners
    ]
    for _, name, path in stored:
        found = tmp_path / "assets" / path / name
        assert name == "gone" or found.read_text() == name


def test_a_shared_save_stays_while_one_of_its_roms_still_uses_it(
    scratch_database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0039_add_retro_achievements")
    _insert(scratch_database, "users", username="ada")
    _insert(scratch_database, "platforms", slug="p", fs_slug="p", name="p")
    shared = "users/u/saves/p"
    assets = tmp_path / "assets"
    names = ("taken", "blocked")
    for rom_id in (1, 2):
        _insert(
            scratch_database,
            "roms",
            platform_id=1,
            fs_path="roms/p",
            fs_name=f"{rom_id}.zip",
        )
        for name in names:
            save = {"rom_id": rom_id, "user_id": 1, "file_name": name}
            _insert(scratch_database, "saves", file_path=shared, emulator=name, **save)
    (assets / shared / "1/taken").mkdir(parents=True)
    (assets / shared / "1/taken/taken").write_text("another save")
    # A file where a folder has to go fails the second ROM's copy.
    (assets / shared / "2").mkdir()
    (assets / shared / "2/blocked").write_text("")
    for name in names:
        (assets / shared / name).write_text(name)

    migrate("0040_migrate_assets_paths")

    query = "SELECT file_name, file_path FROM saves"
    for name, path in _rows(scratch_database, query):
        assert (assets / path / name).read_text() == name
    assert (assets / shared / "1/taken/taken").read_text() == "another save"


def test_a_save_name_cannot_reach_another_users_files(
    scratch_database: sa.Engine, migrate: Migrate, tmp_path: Path
) -> None:
    migrate("0039_add_retro_achievements")
    _insert(scratch_database, "users", username="ada")
    _insert(scratch_database, "platforms", slug="p", fs_slug="p", name="p")
    _insert(scratch_database, "roms", platform_id=1, fs_path="roms/p", fs_name="x.zip")
    folder = "users/ada/saves/p"
    (tmp_path / "assets" / folder).mkdir(parents=True)
    victim = tmp_path / "assets/users/bob/saves/p/x.sav"
    victim.parent.mkdir(parents=True)
    victim.write_text("bob")
    # The new folder is one level deeper, so there the name resolves under ada's.
    (tmp_path / "assets/users/ada/bob/saves/p").mkdir(parents=True)
    save = {"rom_id": 1, "user_id": 1, "file_name": "../../../bob/saves/p/x.sav"}
    _insert(scratch_database, "saves", file_path=folder, **save)

    migrate("0040_migrate_assets_paths")

    assert victim.read_text() == "bob"
    assert _rows(scratch_database, "SELECT file_path FROM saves") == [(folder,)]


def test_a_file_name_used_in_two_folders_is_no_duplicate(
    duplicates: sa.Engine, migrate: Migrate
) -> None:
    _insert(duplicates, "roms", platform_id=1, fs_path="roms/p/hacks", fs_name="x.zip")

    migrate("0126_unique_rom_full_path")

    assert _rows(duplicates, "SELECT id FROM roms ORDER BY id") == [(1,), (3,)]


def test_the_database_is_logged_before_a_check_stops_startup() -> None:
    with sync_engine.connect() as connection:
        server = describe_server(connection.dialect)

    with (
        patch("utils.database.unsupported_server_version", return_value="too old"),
        patch.object(log, "info") as info,
        pytest.raises(SystemExit),
    ):
        alembic.config.main(argv=["current"])

    info.assert_called_once_with(f"Database: {server}")
