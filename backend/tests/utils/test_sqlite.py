import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

import alembic.config
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from handler.database.base_handler import sync_engine
from models.collection import VirtualCollection
from models.permission import PermissionGroup, PermissionGroupGrant
from models.platform import Platform
from models.rom import (
    Rom,
    RomFacets,
    RomIdentityKey,
    RomMetadata,
    RomSearch,
    RomSiblingGroup,
    SiblingRom,
)
from utils.database import is_sqlite, is_statement_timeout
from utils.roms_columns import generated_columns
from utils.sqlite_dialect import DRIVER_NAME, limit_statement

SLOW_SELECT = (
    "SELECT COUNT(*) FROM (WITH RECURSIVE n(i) AS "
    "(SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 50000000) SELECT i FROM n)"
)

ROM_VALUES: list[dict[str, Any]] = [
    {
        "igdb_id": 101,
        "igdb_metadata": {
            "genres": ["Role-playing (RPG)", "Adventure"],
            "franchises": ["Zelda"],
            "collections": ["The Legend of Zelda"],
            "companies": ["Nintendo"],
            "game_modes": ["Single player"],
            "keywords": ["dungeon"],
            "age_ratings": [{"rating": "E", "category": "ESRB"}],
            "first_release_date": 911606400,
            "total_rating": "95.4567",
            "total_rating_count": 1200,
            "player_count": "1",
        },
        "ss_metadata": {
            "genres": ["Action"],
            "ss_score": "9.5",
            "first_release_date": 911520000,
            "player_count": "1-2",
        },
        "regions": ["USA", "Europe"],
        "languages": ["En"],
    },
    {
        "genre_source": "ss_metadata",
        "igdb_metadata": {"genres": ["Puzzle"]},
        "ss_metadata": {"genres": ["Strategy"]},
    },
    {
        "gamelist_metadata": {
            "first_release_date": "19950311T000000",
            "average_rating": "0.8",
        },
        "launchbox_metadata": {"esrb": "T - Teen", "genres": []},
        "hltb_metadata": {"main_story": 36000},
    },
    {
        "igdb_metadata": {
            "total_rating": "None",
            "first_release_date": "null",
            "genres": None,
        },
    },
    {"igdb_metadata": {"first_release_date": -315619200, "total_rating": "0"}},
    {},
]


@pytest.fixture(scope="module")
def migrated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("sqlite") / "new" / "romm.db"
    with (
        patch("utils.database.ROMM_DB_DRIVER", "sqlite"),
        patch("utils.database.DB_SQLITE_PATH", str(path)),
    ):
        alembic.config.main(argv=["upgrade", "head"])
    return path


@pytest.fixture
def engine(migrated: Path, tmp_path: Path) -> Iterator[sa.Engine]:
    path = tmp_path / "romm.db"
    with (
        closing(sqlite3.connect(migrated)) as source,
        closing(sqlite3.connect(path)) as copy,
    ):
        source.backup(copy)
    engine = sa.create_engine(sa.URL.create(DRIVER_NAME, database=str(path)))
    yield engine
    engine.dispose()


def _rom(platform_id: int, index: int, **values: object) -> Rom:
    stem = f"Game {index}"
    return Rom(
        platform_id=platform_id,
        name=stem,
        slug=f"game-{index}",
        fs_name=f"{stem}.zip",
        fs_name_no_tags=stem,
        fs_name_no_ext=stem,
        fs_extension="zip",
        fs_path="n64/roms",
        **values,
    )


def _add_roms(engine: sa.Engine) -> None:
    with Session(engine) as session, session.begin():
        platform = Platform(slug="n64", fs_slug="n64", name="Nintendo 64")
        session.add(platform)
        session.flush()
        session.add_all(
            _rom(platform.id, index, **values)
            for index, values in enumerate(ROM_VALUES)
        )


def _comparable(value: object) -> object:
    """PostgreSQL keeps every decimal, and the others read a JSON null list as NULL."""
    if value == []:
        return None
    return round(value, 2) if isinstance(value, float) else value


def _derived_values(engine: sa.Engine) -> dict[str, list[object]]:
    generated = [
        Rom.__table__.c[column.name]
        for column in generated_columns(False, sqlite=True)
        if column.name in Rom.__table__.c
    ]
    skipped = {"rom_id", "platform_id", "created_at", "updated_at"}
    queries = {
        "roms": sa.select(Rom.name, *generated).order_by(Rom.name),
        "roms_facets": sa.select(
            Rom.name, *(c for c in RomFacets.__table__.c if c.name not in skipped)
        )
        .join(RomFacets, RomFacets.rom_id == Rom.id)
        .order_by(Rom.name),
        "roms_metadata": sa.select(
            Rom.name, *(c for c in RomMetadata.__table__.c if c.name not in skipped)
        )
        .join(RomMetadata, RomMetadata.rom_id == Rom.id)
        .order_by(Rom.name),
        "roms_search": sa.select(Rom.name, RomSearch.titles)
        .join(RomSearch, RomSearch.rom_id == Rom.id)
        .order_by(Rom.name),
        "rom_identity_keys": sa.select(
            Rom.name, RomIdentityKey.provider, RomIdentityKey.provider_id
        )
        .join(RomIdentityKey, RomIdentityKey.rom_id == Rom.id)
        .order_by(Rom.name, RomIdentityKey.provider),
    }
    with engine.connect() as conn:
        return {
            name: [
                tuple(_comparable(value) for value in row)
                for row in conn.execute(query).all()
            ]
            for name, query in queries.items()
        }


class TestSchema:
    def test_derives_the_same_values_as_the_running_engine(self, engine: sa.Engine):
        _add_roms(engine)
        _add_roms(sync_engine)

        expected = _derived_values(sync_engine)

        assert len(expected["roms"]) == len(ROM_VALUES)
        assert _derived_values(engine) == expected

    def test_updates_the_derived_tables_with_the_rom(self, engine: sa.Engine):
        _add_roms(engine)
        with Session(engine) as session, session.begin():
            rom = session.scalars(sa.select(Rom).where(Rom.name == "Game 0")).one()
            rom.igdb_id = 202
            rom.igdb_metadata = {"genres": ["Racing"]}
            rom_id = rom.id

        with engine.connect() as conn:
            genres = conn.scalar(
                sa.select(RomFacets.genres).where(RomFacets.rom_id == rom_id)
            )
            keys = conn.scalars(
                sa.select(RomIdentityKey.provider_id).where(
                    RomIdentityKey.rom_id == rom_id
                )
            ).all()

        assert genres == ["Racing"]
        assert keys == ["202"]

    def test_deleting_a_rom_empties_its_derived_rows(self, engine: sa.Engine):
        _add_roms(engine)
        with engine.begin() as conn:
            conn.execute(sa.delete(Rom))

        with engine.connect() as conn:
            for model in (RomFacets, RomSearch, RomIdentityKey):
                assert conn.scalar(sa.select(sa.func.count()).select_from(model)) == 0

    def test_views_group_siblings_and_shared_metadata(self, engine: sa.Engine):
        with Session(engine) as session, session.begin():
            platform = Platform(slug="n64", fs_slug="n64", name="Nintendo 64")
            session.add(platform)
            session.flush()
            roms = [
                _rom(platform.id, index, igdb_metadata={"genres": ["Puzzle"]})
                for index in range(3)
            ]
            session.add_all(roms)
            session.flush()
            session.add_all(
                RomSiblingGroup(rom_id=rom.id, group_id=roms[0].id) for rom in roms[:2]
            )
            ids = [rom.id for rom in roms]

        with engine.connect() as conn:
            siblings = conn.execute(
                sa.select(SiblingRom.rom_id, SiblingRom.sibling_rom_id).order_by(
                    SiblingRom.rom_id
                )
            ).all()
            collections = conn.execute(
                sa.select(VirtualCollection.name, VirtualCollection.rom_ids)
            ).all()

        assert [tuple(row) for row in siblings] == [
            (ids[0], ids[1]),
            (ids[1], ids[0]),
        ]
        assert [(name, set(rom_ids)) for name, rom_ids in collections] == [
            ("Puzzle", set(ids))
        ]

    def test_seeds_the_groups_the_migrations_seed(self, engine: sa.Engine):
        groups = sa.select(
            PermissionGroup.system_key,
            PermissionGroup.name,
            PermissionGroup.description,
            PermissionGroup.is_default,
            PermissionGroup.color,
        ).where(PermissionGroup.system_key.is_not(None))
        grants = (
            sa.select(
                PermissionGroup.system_key,
                PermissionGroupGrant.entity,
                PermissionGroupGrant.action,
                PermissionGroupGrant.own_only,
            )
            .join(PermissionGroup.grants)
            .where(PermissionGroup.system_key.is_not(None))
        )

        with engine.connect() as conn, sync_engine.connect() as migrated:
            for query in (groups, grants):
                expected = {tuple(row) for row in migrated.execute(query)}
                assert expected
                assert {tuple(row) for row in conn.execute(query)} == expected

    def test_passes_its_own_integrity_checks(self, engine: sa.Engine):
        _add_roms(engine)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []


class TestTransactions:
    def test_connections_use_wal_and_enforce_foreign_keys(self, engine: sa.Engine):
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1

    def test_a_rolled_back_savepoint_drops_only_its_own_rows(self, engine: sa.Engine):
        with Session(engine) as session, session.begin():
            with session.begin_nested():
                session.add(Platform(slug="kept", fs_slug="kept", name="Kept"))
            nested = session.begin_nested()
            session.add(Platform(slug="dropped", fs_slug="dropped", name="Dropped"))
            session.flush()
            nested.rollback()

        with engine.connect() as conn:
            assert conn.scalars(sa.select(Platform.slug)).all() == ["kept"]

    def test_a_rollback_undoes_a_released_savepoint(self, engine: sa.Engine):
        with Session(engine) as session:
            with session.begin_nested():
                session.add(Platform(slug="gone", fs_slug="gone", name="Gone"))
            session.rollback()

        with engine.connect() as conn:
            assert conn.scalars(sa.select(Platform.slug)).all() == []

    def test_for_update_takes_the_write_lock_before_reading(self, engine: sa.Engine):
        with engine.connect() as holder, engine.connect() as other:
            other.exec_driver_sql("PRAGMA busy_timeout = 0")
            holder.execute(sa.select(Platform.id).with_for_update())

            with pytest.raises(DBAPIError, match="locked"):
                other.execute(sa.insert(Platform).values(slug="a", fs_slug="a"))

            holder.rollback()

    def test_a_reader_is_not_blocked_by_a_writer(self, engine: sa.Engine):
        with engine.connect() as writer, engine.connect() as reader:
            reader.exec_driver_sql("PRAGMA busy_timeout = 0")
            writer.execute(sa.insert(Platform).values(slug="a", fs_slug="a", name="A"))

            assert reader.scalars(sa.select(Platform.slug)).all() == []

            writer.commit()
            assert reader.scalars(sa.select(Platform.slug)).all() == ["a"]

    def test_a_limited_statement_is_stopped_and_the_limit_lifts(
        self, engine: sa.Engine
    ):
        with engine.connect() as conn:
            driver_connection = conn.connection.driver_connection
            limit_statement(driver_connection, 0.05)
            with pytest.raises(DBAPIError) as raised:
                conn.exec_driver_sql(SLOW_SELECT).all()
            limit_statement(driver_connection, None)

            assert is_statement_timeout(raised.value)
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1


@pytest.mark.skipif(not is_sqlite(sync_engine), reason="SQLite's own reflection")
def test_a_generated_column_is_read_back_without_the_rest_of_the_table():
    with sync_engine.connect() as connection:
        columns = {c["name"]: c for c in sa.inspect(connection).get_columns("roms")}

    expression = columns["generated_player_count"]["computed"]["sqltext"]
    assert "arcadedb_metadata" in expression
    assert "FOREIGN KEY" not in expression


@pytest.mark.skipif(not is_sqlite(sync_engine), reason="other engines vary")
def test_a_failed_schema_change_leaves_nothing_behind():
    with pytest.raises(RuntimeError), sync_engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE half_done (id INTEGER)"))
        raise RuntimeError

    assert not sa.inspect(sync_engine).has_table("half_done")
