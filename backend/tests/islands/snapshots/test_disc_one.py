"""A multi-disc game's saves all belong to disc 1."""

import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import event, update
from tests.factories import make_platform, make_rom, make_rom_file, make_save
from tests.islands.snapshots.pushes import (
    SRAM,
    first_push,
    md5,
    part,
    push,
    save_entry,
)

from handler.database import db_rom_handler
from handler.database.base_handler import sync_engine, sync_session
from handler.database.roms_handler import ScannedRom
from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.manifest import Manifest
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.queries import channels_for_slots
from islands.snapshots.write import SAVE_PART, FileMismatch, write_snapshot
from models.channel import Channel
from models.rom import Rom, RomFile
from models.user import User

PLAYLIST = "Game.m3u"
DISC_1 = "Game (Disc 1).chd"
DISC_2 = "Game (Disc 2).chd"


@pytest.fixture
def discs() -> dict[str, RomFile]:
    rom = make_rom(make_platform("psx"), "Game", fs_extension="")
    return {
        name: make_rom_file(rom, name, file_size_bytes=size, sha1_hash=str(size) * 40)
        for size, name in enumerate((PLAYLIST, DISC_1, DISC_2), start=1)
    }


@pytest.fixture
def rom(discs: dict[str, RomFile]) -> Rom:
    rom = db_rom_handler.get_rom(discs[DISC_1].rom_id)
    assert rom is not None
    return rom


def _channel(user: User, rom: Rom, file: RomFile, label: str = "default") -> Channel:
    """A channel keyed to `file` itself instead of its set's disc 1."""
    return db_snapshot_handler.add_channel(
        FileKey.of_file(file).new_channel(user.id, rom.id, rom.platform_id, label)
    )


def _keyed_name(channel_id: uuid.UUID) -> str:
    channel = db_snapshot_handler.get_channel(channel_id)
    assert channel is not None
    return channel.target_file_name


@pytest.mark.parametrize("name", [PLAYLIST, DISC_1, DISC_2])
def test_a_push_naming_any_file_of_the_set_lands_on_disc_one(
    client: TestClient, headers, discs: dict[str, RomFile], name: str
):
    channel_id = uuid.uuid4()
    manifest = {
        "rom_file_id": discs[name].id,
        "channel_id": str(channel_id),
        "label": "default",
        "expected_current_id": None,
        "save": {"hash": md5(SRAM), "shape": "SINGLE", "format": "neutral"},
    }

    response = client.post(
        "/api/snapshots",
        headers=headers,
        files={
            "manifest": (None, json.dumps(manifest), "application/json"),
            "save": ("game.srm", SRAM),
        },
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    assert _keyed_name(channel_id) == DISC_1


@pytest.mark.parametrize("name", [PLAYLIST, DISC_1, DISC_2])
def test_a_new_channel_on_any_file_of_the_set_is_disc_ones(
    client: TestClient, headers, discs: dict[str, RomFile], name: str
):
    response = client.post(
        "/api/channels",
        headers=headers,
        json={"rom_file_id": discs[name].id, "label": "Run"},
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    assert response.json()["rom_file_id"] == discs[DISC_1].id


@pytest.mark.parametrize("asked", [PLAYLIST, DISC_1, DISC_2])
def test_a_client_finds_channels_still_on_another_disc_as_disc_ones(
    client: TestClient,
    headers,
    admin_user: User,
    rom: Rom,
    discs: dict[str, RomFile],
    asked: str,
):
    for name in (PLAYLIST, DISC_2):
        _channel(admin_user, rom, discs[name], name)

    response = client.get(
        "/api/channels", headers=headers, params={"rom_file_id": discs[asked].id}
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert {(c["label"], c["rom_file_id"]) for c in response.json()} == {
        (PLAYLIST, discs[DISC_1].id),
        (DISC_2, discs[DISC_1].id),
    }


async def test_a_push_moves_a_channel_from_another_disc_and_keeps_its_history(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    first = await first_push(admin_user, rom, discs[DISC_2])
    channel_id = first.snapshot.channel_id
    assert channel_id is not None and _keyed_name(channel_id) == DISC_2
    later = b"later progress"

    result = await write_snapshot(
        push(
            admin_user,
            rom,
            discs[DISC_1],
            Manifest(save=save_entry(later)),
            expected=first.snapshot.id,
            channel_id=channel_id,
            parts={SAVE_PART: part(later)},
        )
    )

    assert result.snapshot.channel_id == channel_id
    assert result.snapshot.parent_snapshot_id == first.snapshot.id
    assert _keyed_name(channel_id) == DISC_1


async def test_a_push_to_another_games_channel_is_still_refused(
    admin_user: User, rom: Rom, second_rom: Rom, discs: dict[str, RomFile]
):
    theirs = _channel(admin_user, second_rom, make_rom_file(second_rom, "other.chd"))

    with pytest.raises(FileMismatch):
        await write_snapshot(
            push(
                admin_user,
                rom,
                discs[DISC_1],
                Manifest(save=save_entry()),
                expected=None,
                channel_id=theirs.id,
                parts={SAVE_PART: part(SRAM)},
            )
        )


async def test_a_push_to_another_versions_channel_is_refused(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    hack = make_rom_file(rom, "Other.chd", file_size_bytes=9, sha1_hash="9" * 40)
    on_hack = _channel(admin_user, rom, hack)

    with pytest.raises(FileMismatch):
        await write_snapshot(
            push(
                admin_user,
                rom,
                discs[DISC_1],
                Manifest(save=save_entry()),
                expected=None,
                channel_id=on_hack.id,
                parts={SAVE_PART: part(SRAM)},
            )
        )

    assert _keyed_name(on_hack.id) == "Other.chd"


@pytest.mark.parametrize("extra", ["Game (Bonus Disc).chd", "Cover.jpg"])
def test_a_scan_moves_a_channel_from_a_file_that_comes_with_the_set(
    admin_user: User, rom: Rom, discs: dict[str, RomFile], extra: str
):
    file = make_rom_file(rom, extra, file_size_bytes=9, sha1_hash="9" * 40)
    channel = _channel(admin_user, rom, file)

    db_rom_handler.sync_rom_files(rom.id, db_rom_handler.rom_files_for_rom_id(rom.id))

    assert _keyed_name(channel.id) == DISC_1


async def test_a_channel_on_disc_ones_other_format_stays_and_takes_pushes(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    """The channel stays keyed to the .iso, so removing the .chd beside it would not detach it."""
    iso = make_rom_file(rom, "Game (Disc 1).iso", file_size_bytes=9, sha1_hash="9" * 40)
    channel = _channel(admin_user, rom, iso)
    db_rom_handler.sync_rom_files(rom.id, db_rom_handler.rom_files_for_rom_id(rom.id))
    assert _keyed_name(channel.id) == iso.file_name

    result = await write_snapshot(
        push(
            admin_user,
            rom,
            discs[DISC_1],
            Manifest(save=save_entry()),
            expected=None,
            channel_id=channel.id,
            parts={SAVE_PART: part(SRAM)},
        )
    )

    assert result.snapshot.channel_id == channel.id


@pytest.fixture
def two_versions() -> dict[str, RomFile]:
    """Two versions of a game whose disc 2 is the same file."""
    rom = make_rom(make_platform("psx"), "Game", fs_extension="")
    return {
        name: make_rom_file(rom, name, file_size_bytes=size, sha1_hash=str(size) * 40)
        for name, size in (
            ("Game (Rev 1) (Disc 1).chd", 1),
            ("Game (Rev 1) (Disc 2).chd", 2),
            ("Game (Disc 1).chd", 3),
            ("Game (Disc 2).chd", 2),
        )
    }


def test_a_disc_two_shared_by_two_versions_moves_to_its_own_disc_one(
    admin_user: User, two_versions: dict[str, RomFile]
):
    disc_two = two_versions["Game (Disc 2).chd"]
    rom = db_rom_handler.get_rom(disc_two.rom_id)
    assert rom is not None
    channel = _channel(admin_user, rom, disc_two)

    db_snapshot_handler.move_channels_to_disc_one(rom.id)

    assert _keyed_name(channel.id) == "Game (Disc 1).chd"


async def test_a_push_to_a_disc_two_shared_by_two_versions_is_accepted(
    admin_user: User, two_versions: dict[str, RomFile]
):
    disc_two = two_versions["Game (Disc 2).chd"]
    rom = db_rom_handler.get_rom(disc_two.rom_id)
    assert rom is not None
    channel = _channel(admin_user, rom, disc_two)
    found = db_snapshot_handler.get_channel_file(channel)
    assert found is not None and found.file_name == "Game (Disc 1).chd"

    result = await write_snapshot(
        push(
            admin_user,
            rom,
            two_versions["Game (Disc 1).chd"],
            Manifest(save=save_entry()),
            expected=None,
            channel_id=channel.id,
            parts={SAVE_PART: part(SRAM)},
        )
    )

    assert result.snapshot.channel_id == channel.id
    assert _keyed_name(channel.id) == "Game (Disc 1).chd"


def test_a_slot_with_two_channels_on_disc_one_uses_the_last_played(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    older = _channel(admin_user, rom, discs[DISC_2])
    played = _channel(admin_user, rom, discs[DISC_1])
    with sync_session.begin() as session:
        for channel, day in ((older, 1), (played, 2)):
            session.execute(
                update(Channel)
                .where(Channel.id == channel.id)
                .values(updated_at=datetime(2026, 1, day, tzinfo=timezone.utc))
            )
    db_snapshot_handler.move_channels_to_disc_one(rom.id)

    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id == played.id


def test_asking_for_every_disc_lists_each_channel_once(
    client: TestClient, headers, admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    channel = _channel(admin_user, rom, discs[DISC_2])

    response = client.get(
        "/api/channels",
        headers=headers,
        params={"rom_file_id": [file.id for file in discs.values()]},
    )

    assert [c["id"] for c in response.json()] == [str(channel.id)]


def test_a_sets_channels_are_listed_last_updated_first_in_one_query(
    client: TestClient, headers, admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    channels = {
        name: _channel(admin_user, rom, file, name) for name, file in discs.items()
    }
    newest_first = [DISC_2, PLAYLIST, DISC_1]
    with sync_session.begin() as session:
        for age, name in enumerate(newest_first):
            session.execute(
                update(Channel)
                .where(Channel.id == channels[name].id)
                .values(updated_at=datetime(2026, 1, 10 - age, tzinfo=timezone.utc))
            )
    key_queries: list[str] = []

    def record(_conn, _cursor, statement: str, *_: object) -> None:
        where = statement.replace("\n", " ").partition("WHERE")[2]
        if "channels.target_file_name" in where:
            key_queries.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        response = client.get(
            "/api/channels",
            headers=headers,
            params={"rom_file_id": [file.id for file in discs.values()]},
        )
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)

    assert [c["label"] for c in response.json()] == newest_first
    assert len(key_queries) == 1


def test_a_move_leaves_each_users_channel_its_own(
    admin_user: User, editor_user: User, rom: Rom, discs: dict[str, RomFile]
):
    mine = _channel(admin_user, rom, discs[DISC_2])
    theirs = _channel(editor_user, rom, discs[DISC_2])

    db_snapshot_handler.move_channels_to_disc_one(rom.id)

    for channel, owner in ((mine, admin_user), (theirs, editor_user)):
        stored = db_snapshot_handler.get_channel(channel.id)
        assert stored is not None
        assert (stored.user_id, stored.label, stored.is_public) == (
            owner.id,
            "default",
            False,
        )
        assert stored.target_file_name == DISC_1


def test_a_scan_moves_every_channel_to_disc_one(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    # Both a playlist and a disc can hold a channel of one label, and both are kept.
    channels = [_channel(admin_user, rom, file) for file in discs.values()]

    db_rom_handler.sync_rom_files(rom.id, db_rom_handler.rom_files_for_rom_id(rom.id))

    assert [_keyed_name(c.id) for c in channels] == [DISC_1] * 3


def test_a_new_rom_takes_its_detached_channels_on_disc_one(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    channel = _channel(admin_user, rom, discs[DISC_2])
    db_rom_handler.delete_rom(rom.id)

    [returned] = db_rom_handler.add_scanned_roms(
        [
            ScannedRom(
                {"platform_id": rom.platform_id, "fs_name": "Game", "fs_path": "roms"},
                [
                    RomFile(
                        file_name=file.file_name,
                        file_path=file.file_path,
                        file_size_bytes=file.file_size_bytes,
                        sha1_hash=file.sha1_hash,
                    )
                    for file in discs.values()
                ],
            )
        ]
    )

    stored = db_snapshot_handler.get_channel(channel.id)
    assert stored is not None
    assert (stored.rom_id, stored.target_file_name) == (returned.rom.id, DISC_1)


@pytest.mark.parametrize("lookup", ["slot", "channel"])
def test_finding_disc_one_loads_each_games_files_at_once(
    admin_user: User, rom: Rom, discs: dict[str, RomFile], lookup: str
):
    """A column left out of the lookup's query would load again for every file."""
    channel = _channel(admin_user, rom, discs[DISC_2])
    file_queries: list[str] = []

    def record(_conn, _cursor, statement: str, *_: object) -> None:
        if "FROM rom_files" in statement.replace("\n", " "):
            file_queries.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        with sync_session() as session:
            if lookup == "slot":
                key = (rom.id, "autosave")
                found = channels_for_slots(session, admin_user.id, [key])
                assert found == {key: channel.id}
            else:
                files = db_snapshot_handler.get_channel_files(
                    [channel], session=session
                )
                assert files[channel.id].file_name == DISC_1
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)

    # The slot lookup reads the files again when no channel is on disc 1. The channel
    # lookup reads its file, whether the game may hold a set, the set, then disc 1.
    assert len(file_queries) == (2 if lookup == "slot" else 4)


@pytest.mark.parametrize(
    "files",
    [
        {"a.chd": {"disc_number": 1}, "b.chd": {"disc_number": 2}},
        {"Game (Disc 1).chd": {}, "Game (Disc 2).chd": {}},
        {"Game_CD1_.chd": {}, "Game_CD2_.chd": {}},
        {"Jeu (Disque 1).chd": {}, "Jeu (Disque 2).chd": {}},
        {
            "game.chd": {"file_path": "psx/roms/Game/Disk 1"},
            "game2.chd": {"file_path": "psx/roms/Game/Disk 2"},
        },
        {
            "a.chd": {"title_id": "SLUS-00001"},
            "b.chd": {"title_id": "SLUS-00002"},
            "Game.M3U": {"playlist_title_ids": ["SLUS-00001", "SLUS-00002"]},
        },
    ],
    ids=["header", "tag", "loose-tag", "french-tag", "folders", "playlist"],
)
def test_a_channel_on_disc_two_is_found_as_disc_ones_however_the_set_is_marked(
    admin_user: User, files: dict[str, dict[str, object]]
):
    rom = make_rom(make_platform("psx"), "Game", fs_extension="")
    disc_one, disc_two, *_ = [
        make_rom_file(
            rom,
            name,
            **{
                "file_size_bytes": size,
                "sha1_hash": str(size) * 40,
                # Each set's header count is what groups discs named alike.
                **({"disc_count": 2} if "disc_number" in columns else {}),
                **columns,
            },
        )
        for size, (name, columns) in enumerate(files.items(), start=1)
    ]
    channel = _channel(admin_user, rom, disc_two)

    found = db_snapshot_handler.get_channel_file(channel)

    assert found is not None and found.id == disc_one.id


def test_a_slotted_upload_files_under_disc_one(
    admin_user: User, rom: Rom, discs: dict[str, RomFile]
):
    save = make_save(rom, admin_user, "a.srm", slot="autosave")

    assert save.channel_id is not None
    assert _keyed_name(save.channel_id) == DISC_1


def test_the_rom_names_disc_one_as_its_channel_file(
    client: TestClient, headers, rom: Rom, discs: dict[str, RomFile]
):
    response = client.get(f"/api/roms/{rom.id}", headers=headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["channel_file_id"] == discs[DISC_1].id
