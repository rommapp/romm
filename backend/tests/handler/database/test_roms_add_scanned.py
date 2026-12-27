from typing import Any

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from tests.factories import make_physical_rom, make_rom, make_rom_file

from handler.database import db_rom_handler
from handler.database.base_handler import sync_engine, sync_session
from handler.database.roms_handler import ScannedRom, rom_columns_differ
from handler.scan.new_roms import NO_ARTWORK_PATHS
from models.platform import Platform
from models.rom import Rom, RomFile, RomFileCategory, TrackMeta
from models.user import User

FS_PATH = "test_platform_slug/roms"


def scanned_rom(
    platform: Platform, fs_name: str, *files: RomFile, **attrs: Any
) -> ScannedRom:
    return ScannedRom(
        {"platform_id": platform.id, "fs_name": fs_name, "fs_path": FS_PATH, **attrs},
        files,
    )


def game_file(file_name: str, **columns: Any) -> RomFile:
    return RomFile(file_name=file_name, file_path=FS_PATH, **columns)


def count(session: Session, model: type[Rom] | type[RomFile]) -> int | None:
    return session.scalar(select(func.count()).select_from(model))


def test_stores_a_group_in_one_transaction_with_its_files(platform: Platform):
    commits: list[object] = []

    def record(conn: object) -> None:
        commits.append(conn)

    event.listen(sync_engine, "commit", record)
    try:
        stored = db_rom_handler.add_scanned_roms(
            [
                scanned_rom(platform, "A.zip", game_file("A.zip", sha1_hash="a" * 40)),
                scanned_rom(platform, "Empty"),
                scanned_rom(platform, "B", game_file("1.bin"), game_file("2.bin")),
            ]
        )
    finally:
        event.remove(sync_engine, "commit", record)

    assert len(commits) == 1
    assert [rom.fs_name for rom, _ in stored] == ["A.zip", "Empty", "B"]
    assert [[f.file_name for f in files or ()] for _, files in stored] == [
        ["A.zip"],
        [],
        ["1.bin", "2.bin"],
    ]
    with sync_session() as session:
        for rom, files in stored:
            rows = session.scalars(select(RomFile).where(RomFile.rom_id == rom.id))
            assert {row.id for row in rows} == {file.id for file in files or ()}
        assert stored[0].files
        first_file = session.get_one(RomFile, stored[0].files[0].id)
        assert first_file.sha1_hash == "a" * 40


def test_a_duplicate_stores_none_of_the_group(platform: Platform):
    make_rom(platform, "taken")

    with pytest.raises(IntegrityError):
        db_rom_handler.add_scanned_roms(
            [
                scanned_rom(platform, "new.zip", game_file("new.zip")),
                scanned_rom(platform, "taken.zip", game_file("taken.zip")),
            ]
        )

    with sync_session() as session:
        assert (count(session, Rom), count(session, RomFile)) == (1, 0)


def test_an_empty_group_stores_nothing():
    assert db_rom_handler.add_scanned_roms([]) == []


def test_stored_rows_carry_what_the_scan_reports(platform: Platform):
    """The rows are detached, so a relation left unloaded raises here."""
    stored = db_rom_handler.add_scanned_roms(
        [scanned_rom(platform, f"{name}.zip", name=name) for name in ("A", "B")]
    )

    for rom, _ in stored:
        assert rom.platform.id == platform.id
        assert rom.rom_users == []
        assert rom.metadatum is not None
        assert rom.created_at is not None
        assert rom.missing_from_fs is False


def test_a_stored_row_reads_like_a_reloaded_one(platform: Platform):
    ((rom, files),) = db_rom_handler.add_scanned_roms(
        [scanned_rom(platform, "The Game (USA).zip", name="The Game")]
    )

    reloaded = db_rom_handler.get_rom_simple(rom.id)

    assert reloaded is not None
    columns = Rom.__mapper__.column_attrs.keys()
    loaded = {key for key in columns if key in rom.__dict__}
    assert {"generated_first_release_date", "name_sort_key", "id"} <= loaded
    # MariaDB rounds the timestamps the inserted instance still holds in full.
    for key in (loaded & reloaded.__dict__.keys()) - {"created_at", "updated_at"}:
        assert getattr(rom, key) == getattr(reloaded, key), key


def test_track_metadata_is_stored_with_its_file(platform: Platform):
    song = game_file(
        "song.mp3",
        category=RomFileCategory.SOUNDTRACK,
        track_meta=TrackMeta(title="Green Hill", has_embedded_cover=True),
    )

    ((rom, files),) = db_rom_handler.add_scanned_roms(
        [scanned_rom(platform, "Sonic", song)]
    )
    assert files
    (saved,) = files

    assert saved.track_meta is not None
    with sync_session() as session:
        meta = session.get_one(TrackMeta, saved.id)
        assert (meta.rom_id, meta.title) == (rom.id, "Green Hill")
        assert meta.has_embedded_cover


def test_missing_artwork_paths_are_stored_as_null(platform: Platform):
    """The columns default to "", which reads as an unscanned path."""
    paths = ("path_cover_s", "path_cover_l", "path_manual")

    ((rom, _),) = db_rom_handler.add_scanned_roms(
        [scanned_rom(platform, "A.zip", **NO_ARTWORK_PATHS)]
    )
    defaulted = make_rom(platform, "B")

    with sync_session() as session:
        columns = [getattr(Rom, path) for path in paths]
        query = select(*columns, Rom.path_screenshots)
        assert tuple(session.execute(query.where(Rom.id == rom.id)).one()) == (
            None,
            None,
            None,
            [],
        )
        row = session.execute(select(*columns).where(Rom.id == defaulted.id)).one()
        assert tuple(row) == ("", "", "")


class TestRomColumnsDiffer:
    @pytest.fixture
    def stored(self, platform: Platform) -> Rom:
        return make_rom(platform, "Game", regions=["USA"], summary=None)

    def _scanned(self, stored: Rom, **overrides: Any) -> Rom:
        columns = {
            "id": stored.id,
            "fs_name": stored.fs_name,
            "fs_path": stored.fs_path,
            "name": stored.name,
            "regions": list(stored.regions or []),
        }
        return Rom(**(columns | overrides))

    def test_equal_columns_do_not_differ(self, stored: Rom):
        assert not rom_columns_differ(stored, self._scanned(stored))

    @pytest.mark.parametrize(
        "changed",
        [
            {"name": "Other"},
            {"regions": ["USA", "Europe"]},
            {"url_cover": "file://cover.png"},
            {"igdb_id": 5},
            {"igdb_metadata": {"genres": ["RPG"]}},
            # `merge` writes an explicit None over a stored value.
            {"name": None},
        ],
        ids=lambda changed: "-".join(changed),
    )
    def test_a_changed_column_differs(self, stored: Rom, changed: dict[str, Any]):
        assert rom_columns_differ(stored, self._scanned(stored, **changed))


class TestMissingRomIdentities:
    def test_lists_only_missing_roms_of_the_platform(
        self, platform: Platform, other_platform: Platform, admin_user: User
    ):
        make_rom(platform, "Present", title_id="PRESENT")
        make_rom(other_platform, "Elsewhere", title_id="ELSE", missing_from_fs=True)
        make_physical_rom(platform, admin_user, title_id="BOX", missing_from_fs=True)
        make_rom(platform, "Gone", title_id="GONE", missing_from_fs=True)
        make_rom(
            platform, "Half hashed", crc_hash="aa", md5_hash="bb", missing_from_fs=True
        )

        found = db_rom_handler.get_missing_rom_identities(platform.id)

        assert found.hashes == set()
        assert found.title_ids == {"GONE"}
        assert found.fs_names == {"Gone.zip", "Half hashed.zip"}

    def test_lists_the_files_a_moved_rom_can_be_matched_by(self, platform: Platform):
        folder = make_rom(platform, "Folder", fs_extension="", missing_from_fs=True)
        make_rom_file(folder, "Inside.zip")
        make_rom_file(folder, "Update.zip", file_path=f"{FS_PATH}/Folder/update")
        flat = make_rom(platform, "Flat", missing_from_fs=True)
        make_rom_file(flat, "Flat.zip", file_path=FS_PATH)

        found = db_rom_handler.get_missing_rom_identities(platform.id)

        assert found.file_names == {"Inside.zip", "Flat.zip"}
