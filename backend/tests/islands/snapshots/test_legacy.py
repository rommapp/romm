import weakref

import pytest
from sqlalchemy import event
from tests.factories import make_rom, make_rom_file, make_save

from handler.database import db_rom_handler, db_save_handler
from handler.database.base_handler import sync_session
from islands.snapshots import queries
from islands.snapshots.content.file_key import FileKey
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.slots import channel_label, may_load, sync_file
from models.assets import Save
from models.channel import Channel
from models.platform import Platform
from models.rom import Rom, RomFile, RomFileCategory
from models.user import User


@pytest.mark.parametrize(
    "slot,label",
    [
        ("autosave", "default"),
        ("default", "default"),
        ("Default", "default"),
        ("Primary", "Primary"),
        ("Primary [2026-02-24_21-20-16]", "Primary"),
        ("Primary [2026-02-24_21-20-16-123]", "Primary"),
        ("state_1", None),
        (" [2026-02-24_21-20-16]", None),
    ],
)
def test_a_slot_names_its_channel(slot: str, label: str | None):
    assert channel_label(slot) == label


def _file(name: str, category: RomFileCategory | None = None) -> RomFile:
    return RomFile(file_name=name, file_path="p", file_size_bytes=1, category=category)


@pytest.mark.parametrize(
    "names,expected",
    [
        (["game.sfc"], "game.sfc"),
        (["Game (Track 2).bin", "Game (Track 1).bin", "Game.cue"], "Game.cue"),
        (["Game (Disc 2).chd", "Game (Disc 1).chd"], "Game (Disc 1).chd"),
        (["Game.m3u", "Game.sbi", "Game.zip"], "Game.zip"),
        (["All.m3u", "Alpha.chd", "Beta.chd"], "Alpha.chd"),
        (["Game.m3u"], "Game.m3u"),
    ],
)
def test_the_sync_file_is_the_one_an_emulator_loads(names: list[str], expected: str):
    chosen = sync_file([_file(name) for name in names])

    assert chosen is not None and chosen.file_name == expected


def test_the_sync_file_is_disc_one_even_when_another_sorts_first():
    first, second = _file("Alpha.chd"), _file("Beta.chd")
    first.disc_number, second.disc_number = 2, 1
    first.disc_count = second.disc_count = 2

    chosen = sync_file([first, second, _file("A.m3u")])

    assert chosen is second


def test_another_version_that_sorts_first_stays_the_sync_file():
    names = ["Game (Europe).chd", "Game (USA) (Disc 1).chd", "Game (USA) (Disc 2).chd"]

    chosen = sync_file([_file(name) for name in names])

    assert chosen is not None and chosen.file_name == "Game (Europe).chd"


def test_the_sync_file_skips_a_manual():
    chosen = sync_file(
        [_file("a manual.pdf", RomFileCategory.MANUAL), _file("game.sfc")]
    )

    assert chosen is not None and chosen.file_name == "game.sfc"


@pytest.fixture
def game_file(rom: Rom) -> RomFile:
    return db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="game.sfc",
            file_path=rom.fs_path,
            file_size_bytes=1024,
            sha1_hash="d" * 40,
        )
    )


def test_a_slotted_upload_files_under_the_slots_channel(
    rom: Rom, admin_user: User, game_file: RomFile
):
    first = make_save(rom, admin_user, "a.srm", slot="autosave")
    second = make_save(rom, admin_user, "b.srm", slot="autosave")
    tagged = make_save(rom, admin_user, "c.srm", slot="Run [2026-01-01_00-00-00]")
    retagged = make_save(rom, admin_user, "d.srm", slot="Run [2026-02-01_00-00-00]")
    backup = make_save(rom, admin_user, "e.srm", slot=None)

    assert first.channel_id is not None
    channel = db_snapshot_handler.get_channel(first.channel_id)
    assert channel is not None
    assert channel.label == "default"
    assert channel.target_file_hash == game_file.sha1_hash
    assert second.channel_id == first.channel_id
    assert tagged.channel_id is not None and tagged.channel_id != first.channel_id
    assert retagged.channel_id == tagged.channel_id
    assert backup.channel_id is None


def test_a_renamed_channel_keeps_its_slot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    first = make_save(rom, admin_user, "a.srm", slot="autosave")
    assert first.channel_id is not None
    db_snapshot_handler.update_channel(first.channel_id, {"label": "Main run"})

    later = make_save(rom, admin_user, "b.srm", slot="autosave")

    assert later.channel_id == first.channel_id


def test_a_slot_spelled_in_another_case_shares_its_channel(
    rom: Rom, admin_user: User, game_file: RomFile
):
    first = make_save(rom, admin_user, "a.srm", slot="Second File")

    later = make_save(rom, admin_user, "b.srm", slot="second file")

    assert first.channel_id is not None
    assert later.channel_id == first.channel_id


def _channel(user: User, rom: Rom, key: FileKey) -> Channel:
    """A `default` channel a snapshot client made, with no slotted save linking it."""
    return db_snapshot_handler.add_channel(
        key.new_channel(user.id, rom.id, rom.platform_id, "default")
    )


def _add_cue(rom: Rom) -> RomFile:
    """A cue sheet added beside the game's file, which makes it the ROM's sync file."""
    cue = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="game.cue",
            file_path=rom.fs_path,
            file_size_bytes=80,
            sha1_hash="e" * 40,
        )
    )
    chosen = sync_file(db_rom_handler.rom_files_for_rom_id(rom.id))
    assert chosen is not None and chosen.id == cue.id
    return cue


def test_a_slot_keeps_its_channel_when_an_added_file_moves_the_sync_file(
    rom: Rom, admin_user: User, game_file: RomFile
):
    channel = _channel(admin_user, rom, FileKey.of_file(game_file))
    _add_cue(rom)

    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id == channel.id


def test_a_slot_takes_the_channel_on_the_sync_file_first(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _channel(admin_user, rom, FileKey.of_file(game_file))
    on_cue = _channel(admin_user, rom, FileKey.of_file(_add_cue(rom)))

    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id == on_cue.id


def test_another_roms_channel_on_a_copy_of_the_file_is_not_the_slots(
    rom: Rom, second_rom: Rom, admin_user: User, game_file: RomFile
):
    theirs = _channel(admin_user, second_rom, FileKey.of_file(game_file))
    _add_cue(rom)

    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id is not None and save.channel_id != theirs.id


def test_a_channel_on_a_file_the_rom_no_longer_holds_is_not_the_slots(
    rom: Rom, admin_user: User, game_file: RomFile
):
    gone = _channel(admin_user, rom, FileKey(sha1="f" * 40, name="old.sfc", size=1024))

    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id is not None and save.channel_id != gone.id


def test_slots_are_looked_up_without_holding_every_games_files(
    platform: Platform, admin_user: User, monkeypatch: pytest.MonkeyPatch
):
    """An extracted game can have many thousands of files, and a sync names many games."""
    monkeypatch.setattr(queries, "_FILE_BATCH_SIZE", 2)
    games = [make_rom(platform, f"Game {n}") for n in range(6)]
    channels = {}
    for game in games:
        files = [
            make_rom_file(game, f"{n}.bin", sha1_hash=f"{game.id:039d}{n}")
            for n in range(4)
        ]
        # Not the sync file, so its channel is only found by the game's other files.
        channel = _channel(admin_user, game, FileKey.of_file(files[-1]))
        channels[(game.id, "autosave")] = channel.id
    alive: weakref.WeakSet[RomFile] = weakref.WeakSet()
    most = 0

    def loaded(file: RomFile, _: object) -> None:
        nonlocal most
        alive.add(file)
        most = max(most, len(alive))

    event.listen(RomFile, "load", loaded)
    try:
        with sync_session() as session:
            found = queries.channels_for_slots(session, admin_user.id, channels)
    finally:
        event.remove(RomFile, "load", loaded)

    assert found == channels
    # One game's files, the last of the game before and a batch read ahead.
    assert 0 < most <= 10


def test_moving_a_save_out_of_its_slot_makes_it_a_backup(
    rom: Rom, admin_user: User, game_file: RomFile
):
    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    moved = db_save_handler.update_save(save.id, {"slot": None})

    assert moved.channel_id is None


@pytest.mark.parametrize(
    "core,emulator,emulators,cores,loads",
    [
        ("mgba", "argosy", None, ["MGBA"], True),
        ("mgba", "argosy", None, ["gpsp"], False),
        ("mgba", "retroarch", ["retroarch"], ["gpsp"], False),
        ("mgba", "argosy", ["retroarch"], None, False),
        (None, "retroarch", ["RetroArch"], ["mgba"], True),
        (None, "retroarch", ["dolphin"], None, False),
        (None, None, ["retroarch"], ["mgba"], True),
        ("mgba", "argosy", None, None, True),
        ("mgba", "argosy", [None], [None], True),
    ],
)
def test_cores_decide_before_emulators_and_naming_nothing_loads(
    core: str | None,
    emulator: str | None,
    emulators: list[str | None] | None,
    cores: list[str | None] | None,
    loads: bool,
):
    save = Save(core=core, emulator=emulator)

    assert may_load(save, emulators, cores) is loads


def test_a_channels_file_is_found_without_reading_the_games_other_files(
    rom: Rom, admin_user: User, game_file: RomFile
):
    for n in range(4):
        make_rom_file(rom, f"{n}.bin")
    by_hash = _channel(
        admin_user, rom, FileKey(game_file.sha1_hash, "Old name.sfc", 1024)
    )
    by_name = _channel(
        admin_user, rom, FileKey(None, game_file.file_name, game_file.file_size_bytes)
    )
    loaded: list[str] = []

    def load(file: RomFile, _: object) -> None:
        loaded.append(file.file_name)

    event.listen(RomFile, "load", load)
    try:
        found = db_snapshot_handler.get_channel_files([by_hash, by_name])
    finally:
        event.remove(RomFile, "load", load)

    assert {id: file.id for id, file in found.items()} == {
        by_hash.id: game_file.id,
        by_name.id: game_file.id,
    }
    assert loaded == [game_file.file_name]
