import hashlib
import sys
import wave
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from tests.factories import make_save
from tools import generate_test_data
from tools.seeding.database import advance_sequences

from config.config_manager import config_manager as cm
from config.config_manager import parse_structure_template
from endpoints.sockets import scan as scan_module
from handler.database import db_rom_handler, db_user_handler
from handler.database.base_handler import sync_engine
from handler.filesystem import (
    fs_asset_handler,
    fs_firmware_handler,
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from handler.filesystem.roms_handler import category_for_path_parts
from handler.scan.sources import ScanType
from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.manifest import SaveEntry, snapshot_digest
from islands.snapshots.db import db_snapshot_handler
from models.base import BaseModel
from models.platform import Platform
from models.rom import RomFileCategory
from models.user import User

FILLED_BY_THE_DATABASE = {
    "sibling_roms",
    "virtual_collections",
    "roms_metadata",
    "virtual_collection_roms",
    "rom_identity_keys",
    "roms_facets",
    "roms_search",
}


def seed(
    monkeypatch: pytest.MonkeyPatch, root: Path, *flags: str, wipe: bool = True
) -> None:
    monkeypatch.setattr(db_rom_handler, "invalidate_filter_values_cache", lambda: None)
    monkeypatch.setattr(generate_test_data, "invalidate_all_cached_feeds", lambda: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "generate_test_data.py",
            "--roms", "120",
            "--platforms", "3",
            "--users", "4",
            "--collections", "3",
            "--play-sessions", "20",
            "--soundtrack-share", "0.2",
            "--no-images",
            "--image-workers", "1",
            *(["--wipe"] if wipe else []),
            "--assets-path", str(root / "assets"),
            "--library-path", str(root / "library"),
            *flags,
        ],
    )  # fmt: skip
    assert generate_test_data.main() == 0


def rows(name: str) -> list[sa.RowMapping]:
    with sync_engine.connect() as conn:
        return list(
            conn.execute(sa.select(BaseModel.metadata.tables[name])).mappings().all()
        )


def test_a_seed_puts_rows_in_every_table_the_migration_copies(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    names = set(BaseModel.metadata.tables) - FILLED_BY_THE_DATABASE
    assert sorted(name for name in names if not rows(name)) == []


@pytest.mark.parametrize("name", ["saves", "states", "memory_card_versions"])
def test_every_record_has_a_labelled_file_that_matches_it(monkeypatch, tmp_path, name):
    seed(monkeypatch, tmp_path)

    for row in rows(name):
        content = (
            tmp_path / "assets" / row["file_path"] / row["file_name"]
        ).read_bytes()
        assert row["file_name"].startswith("SEED_")
        assert f"file: {row['file_name']}\n".encode() in content
        assert content.startswith(b"ROMM SEED FILE")
        assert f"id: {row['id']}\n".encode() in content
        assert len(content) == row["file_size_bytes"]
        if "content_hash" in row:
            assert hashlib.md5(content).hexdigest() == row["content_hash"]


def test_screenshots_are_pictures_and_games_have_stub_files(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    shot = rows("screenshots")[0]
    picture = tmp_path / "assets" / shot["file_path"] / shot["file_name"]
    assert picture.read_bytes().startswith(b"\x89PNG")
    gone = {row["id"] for row in rows("roms") if row["missing_from_fs"]}
    for row in rows("rom_files"):
        path = tmp_path / "library" / row["file_path"] / row["file_name"]
        assert path.is_file() is (row["rom_id"] not in gone)


async def test_a_scan_finds_exactly_the_games_that_were_seeded(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)
    monkeypatch.setattr(fs_rom_handler, "base_path", (tmp_path / "library").resolve())

    platforms = {row["id"]: row for row in rows("platforms")}
    games = rows("roms")
    for platform in platforms.values():
        seeded = {
            (game["fs_path"], game["fs_name"])
            for game in games
            if game["platform_id"] == platform["id"] and not game["missing_from_fs"]
        }
        if not seeded:
            continue
        found = await fs_rom_handler.get_roms(Platform(fs_slug=platform["fs_slug"]))
        assert {(rom["fs_path"], rom["fs_name"]) for rom in found} == seeded


@pytest.mark.parametrize("scan_type", [ScanType.QUICK, ScanType.COMPLETE])
async def test_a_real_scan_leaves_a_seeded_library_as_it_was(
    monkeypatch, tmp_path, scan_type
):
    seed(monkeypatch, tmp_path)
    for handler, folder in (
        (fs_rom_handler, "library"),
        (fs_platform_handler, "library"),
        (fs_firmware_handler, "library"),
        (fs_asset_handler, "assets"),
        (fs_resource_handler, "resources"),
    ):
        root = tmp_path / folder
        root.mkdir(exist_ok=True)
        monkeypatch.setattr(handler, "base_path", root.resolve())
    monkeypatch.setattr(scan_module, "_get_socket_manager", AsyncMock)

    def library() -> dict[str, set[object]]:
        return {
            "games": {
                (row["id"], row["fs_path"], row["fs_name"]) for row in rows("roms")
            },
            "missing games": {
                row["fs_name"] for row in rows("roms") if row["missing_from_fs"]
            },
            "files": {
                (row["rom_id"], row["file_path"], row["file_name"])
                for row in rows("rom_files")
                if row["rom_id"] not in gone
            },
            "missing firmware": {
                row["file_name"] for row in rows("firmware") if row["missing_from_fs"]
            },
            "platforms": {
                (row["fs_slug"], row["missing_from_fs"]) for row in rows("platforms")
            },
        }

    gone = {row["id"] for row in rows("roms") if row["missing_from_fs"]}
    before = library()

    stats = await scan_module.scan_platforms(
        platform_ids=[], metadata_sources=[], scan_type=scan_type
    )

    assert stats.scanned_roms == len(rows("roms")) - len(gone) > 100
    assert stats.new_roms == 0
    after = library()
    for kind, seeded in before.items():
        assert after[kind] - seeded == set(), f"the scan added {kind}"
        assert seeded - after[kind] == set(), f"the scan removed {kind}"


def test_a_game_with_extras_is_a_folder_that_holds_them(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    games = {row["id"]: row for row in rows("roms")}
    files: dict[int, list[sa.RowMapping]] = {}
    for row in rows("rom_files"):
        files.setdefault(row["rom_id"], []).append(row)
    folders = 0
    for rom_id, owned in files.items():
        game = games[rom_id]
        root = f"{game['fs_path']}/{game['fs_name']}"
        if len(owned) == 1 and owned[0]["file_name"] == game["fs_name"]:
            assert owned[0]["file_path"] == game["fs_path"]
            continue
        folders += 1
        assert game["fs_extension"] == ""
        for row in owned:
            below = row["file_path"].removeprefix(root).strip("/").split("/")
            expected = RomFileCategory(row["category"])
            assert category_for_path_parts([p for p in below if p]) == (
                None if expected == RomFileCategory.GAME else expected
            )
    assert folders


def test_user_files_sit_in_the_folders_the_app_uses(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    games = {row["id"]: row for row in rows("roms")}
    slugs = {row["id"]: row["fs_slug"] for row in rows("platforms")}
    builders = {
        "saves": fs_asset_handler.build_saves_file_path,
        "states": fs_asset_handler.build_states_file_path,
        "screenshots": fs_asset_handler.build_screenshots_file_path,
    }
    for name, build in builders.items():
        for row in rows(name):
            slug = slugs[games[row["rom_id"]]["platform_id"]]
            expected = build(
                User(id=row["user_id"]), slug, row["rom_id"], row.get("emulator")
            )
            assert row["file_path"] == expected
    cards = {row["id"]: row for row in rows("memory_cards")}
    for row in rows("memory_card_versions"):
        card = cards[row["memory_card_id"]]
        assert row["file_path"] == fs_asset_handler.build_memory_cards_file_path(
            User(id=card["user_id"]), card["emulator"], card["id"]
        )


def test_tracks_with_the_same_sound_share_one_file_on_disk(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    tracks = {row["rom_file_id"] for row in rows("track_meta")}
    gone = {row["id"] for row in rows("roms") if row["missing_from_fs"]}
    paths = [
        tmp_path / "library" / row["file_path"] / row["file_name"]
        for row in rows("rom_files")
        if row["id"] in tracks and row["rom_id"] not in gone
    ]
    assert len(paths) > 7
    assert len({path.stat().st_ino for path in paths}) == 7


def test_screenshot_pictures_are_drawn_by_the_workers(monkeypatch, tmp_path):
    drawn: list[str] = []
    original = ProcessPoolExecutor.map

    def spy(pool, job, *iterables, **options):
        drawn.append(job.__name__)
        return original(pool, job, *iterables, **options)

    monkeypatch.setattr(ProcessPoolExecutor, "map", spy)

    seed(monkeypatch, tmp_path, "--image-workers", "2")

    assert "picture" in drawn
    for row in rows("screenshots"):
        path = tmp_path / "assets" / row["file_path"] / row["file_name"]
        assert path.read_bytes().startswith(b"\x89PNG")
        assert path.stat().st_size == row["file_size_bytes"]


def test_asset_rows_are_renamed_in_one_statement_per_table(monkeypatch, tmp_path):
    renames: list[str] = []

    def record(conn, cursor, statement, *args):
        if statement.startswith("UPDATE") and "file_name_no_ext" in statement:
            renames.append(statement.split()[1])

    sa.event.listen(sync_engine, "before_cursor_execute", record)
    try:
        seed(monkeypatch, tmp_path)
    finally:
        sa.event.remove(sync_engine, "before_cursor_execute", record)

    assert sorted(renames) == ["saves", "screenshots", "states"]


def test_a_soundtrack_is_a_short_audible_wav_that_matches_its_rows(
    monkeypatch, tmp_path
):
    seed(monkeypatch, tmp_path)

    tracks = {row["rom_file_id"]: row for row in rows("track_meta")}
    assert tracks
    heard = {}
    for row in rows("rom_files"):
        if row["id"] not in tracks:
            continue
        path = tmp_path / "library" / row["file_path"] / row["file_name"]
        with wave.open(str(path), "rb") as audio:
            assert audio.getnchannels() == 1
            rate = audio.getframerate()
            frames = audio.readframes(audio.getnframes())
            seconds = audio.getnframes() / rate
        assert path.suffix == ".wav"
        assert 6.9 < seconds < 7.1
        assert path.stat().st_size == row["file_size_bytes"] < 160_000
        assert tracks[row["id"]]["duration_seconds"] == pytest.approx(
            seconds, abs=0.001
        )
        assert max(frames) - min(frames) > 100
        heard[frames] = rate
    assert sorted(heard.values()) == [8000] * 4 + [22050] * 3


def test_favorite_tracks_cover_every_sound_across_games(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    tracks = {row["rom_file_id"]: row for row in rows("track_meta")}
    admin = min(row["id"] for row in rows("users"))
    favorites = [
        tracks[row["rom_file_id"]]
        for row in rows("music_favorite_tracks")
        if row["user_id"] == admin
    ]
    assert sorted(track["track"] for track in favorites) == [1, 2, 3, 4, 5, 6, 7]
    assert len({track["rom_id"] for track in favorites}) == 7


def test_the_admin_has_a_game_whose_saves_branch_at_choices(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    admin = min(row["id"] for row in rows("users"))
    owned: dict[int, set[object]] = {}
    for channel in rows("channels"):
        if channel["user_id"] == admin:
            owned.setdefault(channel["rom_id"], set()).add(channel["id"])
    story = max(owned.values(), key=len)
    assert len(story) >= 6

    snapshots = {
        row["id"]: row for row in rows("snapshots") if row["channel_id"] in story
    }
    children: dict[int, list[sa.RowMapping]] = {}
    for snapshot in snapshots.values():
        parent = snapshot["parent_snapshot_id"]
        if parent:
            assert snapshots[parent]["created_at"] < snapshot["created_at"]
            children.setdefault(parent, []).append(snapshot)

    forks = [
        child
        for parent, born in children.items()
        for child in born
        if child["channel_id"] != snapshots[parent]["channel_id"]
    ]
    assert len(forks) >= 5
    choices = {parent for parent, born in children.items() if len(born) > 1}
    assert choices <= {row["snapshot_id"] for row in rows("snapshot_pins")}
    assert "branch" in {str(row["kind"]) for row in snapshots.values()}

    saves = {row["id"]: row for row in rows("saves")}
    for snapshot in snapshots.values():
        save = saves[snapshot["save_id"]]
        path = tmp_path / "assets" / save["file_path"] / save["file_name"]
        assert path.stat().st_size == save["file_size_bytes"]


def test_adding_to_a_library_writes_no_files_for_games_already_in_it(
    monkeypatch, tmp_path
):
    seed(monkeypatch, tmp_path, "--no-files")
    earlier = rows("rom_files")

    seed(monkeypatch, tmp_path, "--seed", "2", wipe=False)

    library = tmp_path / "library"
    assert any(path.is_file() for path in library.rglob("*"))
    written = [
        row["file_name"]
        for row in earlier
        if (library / row["file_path"] / row["file_name"]).exists()
    ]
    assert written == []


@pytest.mark.parametrize("layout", ["roms/{platform}/{game}", "{platform}/roms/{game}"])
def test_games_sit_where_a_scan_looks_for_them(monkeypatch, tmp_path, layout):
    config = cm.get_config()
    structure = parse_structure_template(layout)
    monkeypatch.setitem(config.__dict__, "default_structure", structure)
    monkeypatch.setattr(cm, "get_config", lambda: config)

    seed(monkeypatch, tmp_path)

    folders = {
        row["id"]: structure.games_dir(row["fs_slug"]) for row in rows("platforms")
    }
    games = {row["id"]: row for row in rows("roms")}
    for game in games.values():
        assert game["fs_path"] == folders[game["platform_id"]]
    for row in rows("rom_files"):
        folder = folders[games[row["rom_id"]]["platform_id"]]
        assert f"{row['file_path']}/".startswith(f"{folder}/")


def test_a_channel_points_at_a_snapshot_of_its_own_save(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    snapshots = {row["id"]: row for row in rows("snapshots")}
    saves = {row["id"]: row for row in rows("saves")}
    for channel in rows("channels"):
        current = snapshots[channel["current_snapshot_id"]]
        assert current["channel_id"] == channel["id"]
        assert saves[current["save_id"]]["channel_id"] == channel["id"]


@pytest.mark.skipif(
    sync_engine.dialect.name != "postgresql", reason="only sequences can fall behind"
)
def test_advancing_never_hands_out_an_id_the_app_already_drew():
    sequence = "pg_get_serial_sequence('users', 'id')"
    with sync_engine.begin() as conn:
        conn.execute(sa.text(f"SELECT setval({sequence}, 500)"))  # nosec B608

        advance_sequences(conn)
        advance_sequences(conn)

        drawn = conn.scalar(sa.text(f"SELECT nextval({sequence})"))  # nosec B608
    assert drawn > 500


def test_a_new_save_can_be_added_after_a_seed(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)
    seeded = max(row["id"] for row in rows("saves"))
    rom = db_rom_handler.get_rom(rows("roms")[0]["id"])
    user = db_user_handler.get_user(rows("users")[0]["id"])
    assert rom and user

    assert make_save(rom, user, "after the seed.srm").id > seeded


@pytest.mark.skipif(
    sync_engine.dialect.name != "postgresql", reason="only sequences can fall behind"
)
def test_every_id_sequence_is_past_the_seeded_rows(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    behind = []
    with sync_engine.connect() as conn:
        for table in BaseModel.metadata.tables.values():
            column = table.columns.get("id")
            if column is None or not isinstance(column.type, sa.Integer):
                continue
            sequence = conn.scalar(
                sa.select(sa.func.pg_get_serial_sequence(table.name, "id"))
            )
            if not sequence:
                continue
            last, called = conn.execute(
                sa.text(f"SELECT last_value, is_called FROM {sequence}")  # nosec B608
            ).one()
            if (conn.scalar(sa.select(sa.func.max(column))) or 0) >= last + called:
                behind.append(table.name)
    assert behind == []


def test_every_channel_is_found_by_its_game_file(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    files: dict[int, sa.RowMapping] = {}
    for row in sorted(rows("rom_files"), key=lambda row: row["id"]):
        if row["category"] == RomFileCategory.GAME:
            files.setdefault(row["rom_id"], row)
    for channel in rows("channels"):
        file = files[channel["rom_id"]]
        key = FileKey(file["sha1_hash"], file["file_name"], file["file_size_bytes"])
        found = db_snapshot_handler.get_channels_for_files(
            channel["user_id"], channel["platform_id"], [key]
        )
        assert channel["id"] in [match.id for match in found]


def test_a_snapshot_digest_matches_its_stored_save_and_states(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    saves = {row["id"]: row for row in rows("saves")}
    states = {row["id"]: row for row in rows("states")}
    banks: dict[int, dict[str, dict[str, str]]] = {}
    for bank in rows("snapshot_states"):
        cores = banks.setdefault(bank["snapshot_id"], {})
        content = states[bank["state_id"]]["content_hash"]
        cores.setdefault(bank["core"], {})[bank["slot"]] = content
    for snapshot in rows("snapshots"):
        save = saves[snapshot["save_id"]]
        entry = SaveEntry(save["content_hash"], save["shape"], save["format"])
        assert snapshot["digest"] == snapshot_digest(
            entry, banks.get(snapshot["id"], {})
        )


def test_files_can_be_left_out(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path, "--no-files")

    assert not (tmp_path / "assets").exists()
    assert rows("saves")


def test_an_existing_file_is_never_overwritten(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)
    row = rows("rom_files")[0]
    kept = tmp_path / "library" / row["file_path"] / row["file_name"]
    kept.write_bytes(b"a real game")

    seed(monkeypatch, tmp_path)

    assert kept.read_bytes() == b"a real game"


def test_a_save_name_says_which_game_user_and_slot_it_belongs_to(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)

    games = {row["id"]: row for row in rows("roms")}
    for row in rows("saves"):
        name = row["file_name"]
        assert name.startswith(f"SEED_save-{row['id']}_")
        assert f"_rom-{row['rom_id']}_user-{row['user_id']}_" in name
        assert not row["slot"] or f"_slot-{row['slot']}_" in name
        assert games[row["rom_id"]]["name"].split()[0].lower() in name
