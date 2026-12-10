import asyncio
from datetime import datetime, timezone
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from rq.exceptions import DuplicateJobError
from sqlalchemy import event
from tests.factories import (
    STEAM_ID,
    make_physical_rom,
    make_platform,
    make_rom,
    make_save,
    steam_player_summary,
)

from adapters.services.steam import SteamWebAPIError
from adapters.services.steam_types import (
    SteamOwnedGame,
    SteamPlayerAchievement,
)
from endpoints.responses.identity import UserSchema
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_collection_handler,
    db_platform_handler,
    db_rom_handler,
    db_steam_library_handler,
    db_user_handler,
)
from handler.database.base_handler import sync_engine
from handler.database.roms_handler import DBRomsHandler
from handler.metadata import meta_igdb_handler, meta_steam_handler
from handler.steam_library.account import (
    link_steam_profile,
    resolve_steam_account,
    unlink_steam_profile,
)
from handler.steam_library.achievements import (
    SteamUserGameProgression,
    is_steam_game_completed,
    queue_steam_achievements_sync,
    sync_steam_achievements,
)
from handler.steam_library.client import SteamLibraryError, steam_web_api
from handler.steam_library.library import (
    STEAM_FS_SUBDIR,
    steam_library_platform,
    sync_steam_library,
)
from models.collection import Collection, SmartCollection
from models.platform import Platform
from models.rom import Rom, RomUserStatus
from models.user import User


@pytest.fixture
def steam_api():
    api = MagicMock()
    api.get_player_summary = AsyncMock(
        return_value={"steamid": STEAM_ID, "personaname": "Gabe"}
    )
    api.get_owned_games = AsyncMock(return_value=[])
    api.get_player_achievements = AsyncMock(return_value=[])
    # Each module binds its own name for the client factory.
    with (
        patch("handler.steam_library.account.steam_web_api", return_value=api),
        patch("handler.steam_library.library.steam_web_api", return_value=api),
        patch("handler.steam_library.achievements.steam_web_api", return_value=api),
    ):
        yield api


@pytest.fixture(autouse=True)
def queue_achievements():
    with patch("handler.steam_library.library.queue_steam_achievements_sync") as queue:
        yield queue


async def test_describes_the_signed_in_account(steam_api: MagicMock):
    summary = await resolve_steam_account(STEAM_ID)

    assert summary["steamid"] == STEAM_ID
    steam_api.get_player_summary.assert_awaited_once_with(STEAM_ID)


@pytest.mark.parametrize("steam_id", ["", "gabe", "123", f"{STEAM_ID}0"])
async def test_only_a_steamid64_is_accepted(steam_id: str, steam_api: MagicMock):
    with pytest.raises(SteamLibraryError, match="isn't a SteamID64"):
        await resolve_steam_account(steam_id)

    steam_api.get_player_summary.assert_not_awaited()


async def test_an_unknown_id_is_an_error(steam_api: MagicMock):
    steam_api.get_player_summary.return_value = None

    with pytest.raises(SteamLibraryError, match=STEAM_ID):
        await resolve_steam_account(STEAM_ID)


async def test_a_steam_failure_is_reported_as_a_library_error(steam_api: MagicMock):
    steam_api.get_player_summary.side_effect = SteamWebAPIError("Steam rejected it")

    with pytest.raises(SteamLibraryError, match="Steam rejected it"):
        await resolve_steam_account(STEAM_ID)


@patch("handler.steam_library.client.STEAM_API_KEY", None)
def test_needs_an_api_key():
    with pytest.raises(SteamLibraryError, match="STEAM_API_KEY"):
        steam_web_api()


@pytest.fixture
def steam_user(admin_user: User) -> User:
    db_user_handler.update_user(admin_user.id, {"steam_id": STEAM_ID})
    user = db_user_handler.get_user(admin_user.id)
    assert user is not None
    return user


@pytest.fixture
def win() -> Platform:
    return make_platform("win")


def _game(
    app_id: int, name: str, playtime: int = 0, last_played: int = 0
) -> SteamOwnedGame:
    return {
        "appid": app_id,
        "name": name,
        "playtime_forever": playtime,
        "rtime_last_played": last_played,
    }


async def test_creates_metadata_only_roms_for_games_not_in_the_library(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        _game(220, "Half-Life 2", playtime=90, last_played=1_700_000_000)
    ]

    result = await sync_steam_library(steam_user)

    assert (result.owned, result.linked, result.created, result.removed) == (1, 0, 1, 0)
    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    rom = db_rom_handler.get_rom(entry.rom_id)
    assert rom is not None
    assert rom.platform_id == win.id
    assert rom.name == "Half-Life 2"
    assert rom.steam_id == 220
    assert rom.is_metadata_only
    assert rom.fs_name == "Half-Life 2 (steam-220)"
    assert rom.fs_path.endswith(f"/{STEAM_FS_SUBDIR}")
    assert not rom.has_file_on_disk
    assert entry.playtime_minutes == 90
    assert entry.last_played_at is not None
    assert entry.last_played_at.replace(tzinfo=None) == datetime.fromtimestamp(
        1_700_000_000, timezone.utc
    ).replace(tzinfo=None)
    assert result.unmatched_rom_ids == [rom.id]


async def test_creating_metadata_only_roms_clears_the_gallery_caches(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]

    with patch.object(DBRomsHandler, "invalidate_filter_values_cache") as invalidate:
        await sync_steam_library(steam_user)

    invalidate.assert_called_once_with()


async def test_links_a_rom_already_in_the_library(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    owned_copy = make_rom(win, "Portal", steam_id=400)
    steam_api.get_owned_games.return_value = [_game(400, "Portal")]

    result = await sync_steam_library(steam_user)

    assert (result.linked, result.created) == (1, 0)
    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert entry.rom_id == owned_copy.id
    assert entry.last_played_at is None
    assert result.unmatched_rom_ids == []


async def test_prefers_a_rom_with_a_file_over_a_metadata_only_one(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    make_rom(
        win,
        "Portal 2",
        fs_stem="Portal 2 (steam-620)",
        steam_id=620,
        is_metadata_only=True,
    )
    with_file = make_rom(make_platform("linux"), "Portal 2", steam_id=620)
    steam_api.get_owned_games.return_value = [_game(620, "Portal 2")]

    await sync_steam_library(steam_user)

    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert entry.rom_id == with_file.id


@pytest.mark.parametrize(
    ("kind", "overrides"),
    [
        ("physical", {"is_physical": True}),
        ("missing", {"missing_from_fs": True}),
    ],
)
async def test_prefers_a_rom_with_a_file_over_one_without(
    kind: str,
    overrides: dict[str, Any],
    steam_api: MagicMock,
    steam_user: User,
    win: Platform,
):
    """A copy with no readable file loses even when it was created first."""
    make_rom(make_platform("linux"), "Portal 2", steam_id=620, **overrides)
    with_file = make_rom(make_platform("mac"), "Portal 2", steam_id=620)
    steam_api.get_owned_games.return_value = [_game(620, "Portal 2")]

    await sync_steam_library(steam_user)

    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert entry.rom_id == with_file.id


HADES = 1145360


async def _imported_then_added_by_hand(
    steam_api: MagicMock, user: User, win: Platform
) -> tuple[Rom, Rom]:
    """Import Hades from the library, then add it by hand, as a physical game."""
    steam_api.get_owned_games.return_value = [_game(HADES, "Hades")]
    await sync_steam_library(user)
    [entry] = db_steam_library_handler.get_entries(user.id)
    imported = db_rom_handler.get_rom(entry.rom_id)
    assert imported is not None
    return imported, make_physical_rom(win, user, steam_id=HADES)


def _set_status(rom: Rom, user: User, status: RomUserStatus) -> None:
    rom_user = db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    db_rom_handler.update_rom_user(rom_user.id, {"status": status})


async def test_a_game_added_by_hand_replaces_its_metadata_only_copy(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    imported, added = await _imported_then_added_by_hand(steam_api, steam_user, win)

    result = await sync_steam_library(steam_user)

    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert entry.rom_id == added.id
    assert result.duplicates_removed == 1
    assert db_rom_handler.get_rom(imported.id) is None


async def test_a_metadata_only_copy_marked_complete_like_the_added_game_is_removed(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    imported, added = await _imported_then_added_by_hand(steam_api, steam_user, win)
    for rom in (imported, added):
        _set_status(rom, steam_user, RomUserStatus.COMPLETED_100)

    await sync_steam_library(steam_user)

    assert db_rom_handler.get_rom(imported.id) is None


def _rate(rom: Rom, user: User) -> None:
    rom_user = db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    db_rom_handler.update_rom_user(rom_user.id, {"rating": 8})


def _collect(rom: Rom, user: User) -> None:
    collection = db_collection_handler.add_collection(
        Collection(name="Roguelikes", description="", user_id=user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom.id], visibility=UNRESTRICTED
    )


@pytest.mark.parametrize(
    "keep",
    [
        lambda rom, user: make_save(rom, user, "hades.sav"),
        _rate,
        _collect,
        lambda rom, user: _set_status(rom, user, RomUserStatus.COMPLETED_100),
    ],
    ids=["save", "rating", "collection", "status only it has"],
)
async def test_a_metadata_only_copy_holding_someones_data_is_kept(
    keep: Any, steam_api: MagicMock, steam_user: User, win: Platform
):
    imported, added = await _imported_then_added_by_hand(steam_api, steam_user, win)
    keep(imported, steam_user)

    result = await sync_steam_library(steam_user)

    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert entry.rom_id == added.id
    assert result.duplicates_removed == 0
    assert db_rom_handler.get_rom(imported.id) is not None


async def test_imported_games_reach_collections_that_do_not_filter_on_steam(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    """A metadata-only rom is a library row, so it cannot wait on the metadata scan."""
    collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Windows games",
            description="",
            user_id=steam_user.id,
            filter_criteria={"platform_ids": [win.id]},
        )
    )
    db_collection_handler.refresh_smart_collections()
    seeded = db_collection_handler.get_smart_collection(collection.id)
    assert seeded is not None and seeded.rom_count == 0
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]

    await sync_steam_library(steam_user)

    after = db_collection_handler.get_smart_collection(collection.id)
    assert after is not None and after.rom_count == 1


async def test_a_second_sync_reuses_the_metadata_only_rom(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]
    await sync_steam_library(steam_user)

    result = await sync_steam_library(steam_user)

    assert (result.linked, result.created) == (1, 0)
    assert len(db_steam_library_handler.get_entries(steam_user.id)) == 1


async def test_a_metadata_only_rom_that_lost_its_steam_id_is_relinked(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]
    await sync_steam_library(steam_user)
    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    db_rom_handler.update_rom(entry.rom_id, {"steam_id": None})

    result = await sync_steam_library(steam_user)

    assert result.created == 0
    [relinked] = db_steam_library_handler.get_entries(steam_user.id)
    assert relinked.rom_id == entry.rom_id
    rom = db_rom_handler.get_rom(entry.rom_id)
    assert rom is not None and rom.steam_id == 220


async def test_forgets_games_no_longer_owned(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        _game(220, "Half-Life 2"),
        _game(400, "Portal"),
    ]
    await sync_steam_library(steam_user)
    steam_api.get_owned_games.return_value = [_game(400, "Portal", playtime=30)]

    result = await sync_steam_library(steam_user)

    assert result.removed == 1
    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    assert (entry.steam_app_id, entry.playtime_minutes) == (400, 30)


async def test_an_unchanged_library_writes_no_entry(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        _game(220, "Half-Life 2", playtime=90, last_played=1_700_000_000)
    ]
    await sync_steam_library(steam_user)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        await sync_steam_library(steam_user)
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)

    assert not [s for s in statements if s.startswith("UPDATE steam_library_entries")]


async def test_a_matched_metadata_only_rom_is_not_scanned_again(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]
    [rom_id] = (await sync_steam_library(steam_user)).unmatched_rom_ids
    db_rom_handler.update_rom(rom_id, {"url_cover": "https://example.com/cover.jpg"})

    result = await sync_steam_library(steam_user)

    assert result.unmatched_rom_ids == []


@pytest.fixture
def steam_metadata_on():
    with patch.object(type(meta_steam_handler), "is_enabled", return_value=True):
        yield


@pytest.mark.usefixtures("steam_metadata_on")
async def test_a_game_another_source_matched_is_asked_of_steam(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]
    [rom_id] = (await sync_steam_library(steam_user)).unmatched_rom_ids
    db_rom_handler.update_rom(rom_id, {"url_cover": "https://example.com/cover.jpg"})

    result = await sync_steam_library(steam_user)

    assert (result.unmatched_rom_ids, result.missing_steam_rom_ids) == ([], [rom_id])


@pytest.mark.usefixtures("steam_metadata_on")
async def test_a_game_added_by_hand_without_steam_data_is_asked_of_steam(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    added = make_physical_rom(win, steam_user, steam_id=HADES)
    steam_api.get_owned_games.return_value = [_game(HADES, "Hades")]

    result = await sync_steam_library(steam_user)

    assert result.missing_steam_rom_ids == [added.id]


@pytest.mark.usefixtures("steam_metadata_on")
async def test_a_game_steam_matched_or_with_a_file_is_not_asked_again(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    make_physical_rom(
        win, steam_user, steam_id=HADES, steam_metadata={"genres": ["Action"]}
    )
    make_rom(win, "Portal", steam_id=400)
    steam_api.get_owned_games.return_value = [
        _game(HADES, "Hades"),
        _game(400, "Portal"),
    ]

    result = await sync_steam_library(steam_user)

    assert result.missing_steam_rom_ids == []


async def test_games_are_not_asked_of_steam_while_its_metadata_is_off(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    make_physical_rom(win, steam_user, steam_id=HADES)
    steam_api.get_owned_games.return_value = [_game(HADES, "Hades")]

    with patch.object(type(meta_steam_handler), "is_enabled", return_value=False):
        result = await sync_steam_library(steam_user)

    assert result.missing_steam_rom_ids == []


async def test_a_sync_moves_an_owned_on_steam_smart_collection(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    rom = make_rom(win, "Portal", steam_id=400)
    smart_collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Owned on Steam",
            description="",
            user_id=steam_user.id,
            filter_criteria={"owned_on_steam": True},
        )
    )
    steam_api.get_owned_games.return_value = [_game(400, "Portal")]

    await sync_steam_library(steam_user)

    after = db_collection_handler.get_smart_collection(smart_collection.id)
    assert after is not None and after.rom_ids == [rom.id]


async def test_a_sync_checks_only_the_owners_owned_on_steam_collections(
    steam_api: MagicMock, steam_user: User, editor_user: User, win: Platform
):
    rom = make_rom(win, "Portal", steam_id=400)
    owners, _, _ = (
        db_collection_handler.add_smart_collection(
            SmartCollection(
                name=name, description="", user_id=user.id, filter_criteria=criteria
            )
        )
        for name, user, criteria in (
            ("Owned", steam_user, {"owned_on_steam": True}),
            ("Theirs", editor_user, {"owned_on_steam": True}),
            ("Portal", steam_user, {"search_term": "Portal"}),
        )
    )
    steam_api.get_owned_games.return_value = [_game(400, "Portal")]

    with patch.object(
        db_rom_handler,
        "get_smart_collection_matches",
        wraps=db_rom_handler.get_smart_collection_matches,
    ) as matches:
        await sync_steam_library(steam_user)

    checked = {call.kwargs["smart_collection"].id for call in matches.call_args_list}
    assert checked == {owners.id}
    after = db_collection_handler.get_smart_collection(owners.id)
    assert after is not None and after.rom_ids == [rom.id]


async def test_an_account_unlinked_mid_sync_keeps_its_games_forgotten(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    async def unlink_while_fetching(steam_id: str) -> list[SteamOwnedGame]:
        unlink_steam_profile(steam_user)
        return [_game(220, "Half-Life 2")]

    steam_api.get_owned_games.side_effect = unlink_while_fetching

    with pytest.raises(SteamLibraryError, match="changed during the sync"):
        await sync_steam_library(steam_user)
    assert db_steam_library_handler.get_entries(steam_user.id) == []


async def test_a_private_library_is_an_error(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = None

    with pytest.raises(SteamLibraryError, match="Game details"):
        await sync_steam_library(steam_user)


async def test_an_unlinked_user_is_an_error(admin_user: User):
    with pytest.raises(SteamLibraryError, match="no linked Steam account"):
        await sync_steam_library(admin_user)


async def test_uses_the_existing_win_platform(win: Platform):
    platform = await steam_library_platform()

    assert platform.id == win.id


async def test_creates_the_win_platform_and_its_folder():
    with (
        patch(
            "handler.steam_library.library.fs_platform_handler.add_platform",
            new_callable=AsyncMock,
        ) as add_folder,
        patch.object(
            meta_igdb_handler,
            "get_platform_discovery",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        platform = await steam_library_platform()

    add_folder.assert_awaited_once_with(fs_slug="win")
    assert (platform.slug, platform.fs_slug) == ("win", "win")
    assert db_platform_handler.get_platform_by_slug("win") is not None


async def test_concurrent_first_syncs_create_one_win_platform():
    async def slow_discovery(*_args: object, **_kwargs: object) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return {}

    with (
        patch(
            "handler.steam_library.library.fs_platform_handler.add_platform",
            new_callable=AsyncMock,
        ),
        patch.object(
            meta_igdb_handler, "get_platform_discovery", side_effect=slow_discovery
        ),
    ):
        first, second = await asyncio.gather(
            steam_library_platform(), steam_library_platform()
        )

    assert first.id == second.id
    assert [p.id for p in db_platform_handler.get_platforms() if p.slug == "win"] == [
        first.id
    ]


async def test_a_folder_that_cannot_be_created_is_an_error():
    with patch(
        "handler.steam_library.library.fs_platform_handler.add_platform",
        new_callable=AsyncMock,
        side_effect=PermissionError("read-only"),
    ):
        with pytest.raises(SteamLibraryError, match="platform folder"):
            await steam_library_platform()


def _unlocks(*states: bool) -> list[SteamPlayerAchievement]:
    return [
        {"apiname": f"ACH_{i}", "achieved": int(done), "unlocktime": 1_700_000_000 + i}
        for i, done in enumerate(states)
    ]


HALF_LIFE_2_PLAYED = _game(220, "Half-Life 2", playtime=90, last_played=1_700_000_000)


def _reload(user: User) -> User:
    stored = db_user_handler.get_user(user.id)
    assert stored is not None
    return stored


def _progression(user: User) -> dict[str, Any]:
    return _reload(user).steam_progression or {}


async def _sync_achievements(user: User) -> None:
    """The job the library sync queues, run in place."""
    await sync_steam_achievements(_reload(user))


async def test_a_library_sync_queues_the_achievements_job(
    steam_api: MagicMock, steam_user: User, win: Platform, queue_achievements
):
    await sync_steam_library(steam_user)

    queue_achievements.assert_called_once_with(steam_user.id)


def test_the_achievements_job_is_queued_once_per_user():
    with patch("handler.steam_library.achievements.low_prio_queue") as queue:
        queue.enqueue.side_effect = [None, DuplicateJobError()]
        queue_steam_achievements_sync(7)
        queue_steam_achievements_sync(7)

    first = queue.enqueue.call_args_list[0]
    assert first.kwargs["job_id"] == "steam_achievements_sync_7"
    assert first.kwargs["unique"] is True


async def test_a_sync_stores_unlocks_and_completes_fully_unlocked_games(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    regional_copy = make_rom(win, "Half-Life 2 (EU)", steam_id=220)
    steam_api.get_owned_games.return_value = [
        HALF_LIFE_2_PLAYED,
        _game(400, "Portal", playtime=30, last_played=1_700_000_500),
    ]
    steam_api.get_player_achievements.side_effect = lambda _id, app_id: (
        _unlocks(True, True) if app_id == 220 else _unlocks(True, False)
    )
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    results = {g["rom_steam_id"]: g for g in _progression(steam_user)["results"]}
    assert (results[220]["num_unlocked"], results[220]["num_achievements"]) == (2, 2)
    assert (results[400]["num_unlocked"], results[400]["num_achievements"]) == (1, 2)
    assert results[400]["earned_achievements"] == [
        {"api_name": "ACH_0", "unlock_time": 1_700_000_000}
    ]
    assert results[220]["rtime_last_played"] == 1_700_000_000
    completed = db_rom_handler.get_rom_user(regional_copy.id, steam_user.id)
    assert completed is not None and completed.status == RomUserStatus.COMPLETED_100
    portal_rom_id = next(
        e.rom_id
        for e in db_steam_library_handler.get_entries(steam_user.id)
        if e.steam_app_id == 400
    )
    started = db_rom_handler.get_rom_user(portal_rom_id, steam_user.id)
    assert started is None or started.status is None


async def test_a_game_not_played_since_the_last_sync_is_not_read_again(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)
    await _sync_achievements(steam_user)

    await _sync_achievements(steam_user)
    assert steam_api.get_player_achievements.await_count == 1

    steam_api.get_owned_games.return_value = [
        _game(220, "Half-Life 2", playtime=120, last_played=1_700_009_000)
    ]
    await sync_steam_library(_reload(steam_user))
    await _sync_achievements(steam_user)
    assert steam_api.get_player_achievements.await_count == 2


async def test_a_copy_matched_after_an_unchanged_sync_is_completed(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)
    await _sync_achievements(steam_user)
    later_copy = make_rom(win, "Half-Life 2 (EU)", steam_id=220)

    await _sync_achievements(steam_user)

    assert steam_api.get_player_achievements.await_count == 1
    completed = db_rom_handler.get_rom_user(later_copy.id, steam_user.id)
    assert completed is not None and completed.status == RomUserStatus.COMPLETED_100


async def test_new_completions_refresh_the_users_smart_collections(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)

    with patch.object(
        db_collection_handler, "refresh_smart_collections_for_roms"
    ) as refresh:
        await _sync_achievements(steam_user)
        await _sync_achievements(steam_user)

    [entry] = db_steam_library_handler.get_entries(steam_user.id)
    # The second run changes no status, so it refreshes nothing.
    refresh.assert_called_once_with(
        [entry.rom_id], membership_only=True, user_id=steam_user.id
    )


async def test_a_stale_job_marks_nothing_completed_after_an_unlink(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)
    await _sync_achievements(steam_user)
    stale = _reload(steam_user)
    later_copy = make_rom(win, "Half-Life 2 (EU)", steam_id=220)
    db_user_handler.update_user(steam_user.id, {"steam_id": None})

    await sync_steam_achievements(stale)

    assert db_rom_handler.get_rom_user(later_copy.id, steam_user.id) is None


async def test_a_game_never_played_is_not_read(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [_game(220, "Half-Life 2")]
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    steam_api.get_player_achievements.assert_not_awaited()
    assert _progression(steam_user)["results"] == []


async def test_a_game_without_stats_is_kept_so_it_is_not_read_again(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    [game] = _progression(steam_user)["results"]
    assert (game["num_achievements"], game["num_unlocked"]) == (0, 0)


async def test_a_failed_read_keeps_what_the_last_sync_stored(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = _unlocks(True, False)
    await sync_steam_library(steam_user)
    await _sync_achievements(steam_user)
    steam_api.get_owned_games.return_value = [
        _game(220, "Half-Life 2", playtime=95, last_played=1_700_000_900)
    ]
    steam_api.get_player_achievements.side_effect = SteamWebAPIError(
        "Steam answered with HTTP 500", status=500
    )
    await sync_steam_library(_reload(steam_user))

    await _sync_achievements(steam_user)

    [game] = _progression(steam_user)["results"]
    assert (game["num_unlocked"], game["playtime_forever"]) == (1, 90)


async def test_private_game_details_stop_the_reads(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        HALF_LIFE_2_PLAYED,
        _game(400, "Portal", playtime=30, last_played=1_700_000_500),
    ]
    steam_api.get_player_achievements.return_value = None
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    assert steam_api.get_player_achievements.await_count == 1
    assert _progression(steam_user)["results"] == []


async def test_progression_read_for_an_unlinked_account_is_not_stored(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    await sync_steam_library(steam_user)
    user = _reload(steam_user)

    async def unlink_while_reading(
        _steam_id: str, _app_id: int
    ) -> list[SteamPlayerAchievement]:
        unlink_steam_profile(user)
        return _unlocks(True)

    steam_api.get_player_achievements.side_effect = unlink_while_reading

    await sync_steam_achievements(user)

    assert _progression(user) == {}


async def test_games_past_the_read_budget_wait_for_the_next_sync(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        HALF_LIFE_2_PLAYED,
        _game(400, "Portal", playtime=30, last_played=1_700_000_500),
    ]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)

    with patch(
        "handler.steam_library.achievements.STEAM_ACHIEVEMENT_READS_PER_SYNC", 1
    ):
        await _sync_achievements(steam_user)
        assert len(_progression(steam_user)["results"]) == 1
        await _sync_achievements(steam_user)

    assert {g["rom_steam_id"] for g in _progression(steam_user)["results"]} == {
        220,
        400,
    }
    assert steam_api.get_player_achievements.await_count == 2


async def test_reads_stop_once_the_time_budget_is_spent(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        HALF_LIFE_2_PLAYED,
        _game(400, "Portal", playtime=30, last_played=1_700_000_500),
    ]
    steam_api.get_player_achievements.return_value = _unlocks(True)
    await sync_steam_library(steam_user)

    # The first read starts at once and takes the whole budget.
    with patch(
        "handler.steam_library.achievements.monotonic", side_effect=[0.0, 0.0, 1e9]
    ):
        await _sync_achievements(steam_user)

    assert steam_api.get_player_achievements.await_count == 1
    assert {g["rom_steam_id"] for g in _progression(steam_user)["results"]} == {220}


async def test_reads_stop_after_several_failures_in_a_row(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [
        _game(app_id, f"Game {app_id}", playtime=10, last_played=1_700_000_000)
        for app_id in range(1, 6)
    ]
    steam_api.get_player_achievements.side_effect = SteamWebAPIError(
        "Steam did not answer in time"
    )
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    assert steam_api.get_player_achievements.await_count == 3


async def test_malformed_unlocks_are_coerced_or_dropped(
    steam_api: MagicMock, steam_user: User, win: Platform
):
    steam_api.get_owned_games.return_value = [HALF_LIFE_2_PLAYED]
    steam_api.get_player_achievements.return_value = cast(
        Any,
        [
            {"apiname": "GOOD", "achieved": 1, "unlocktime": "1700000000"},
            {"apiname": "BAD_TIME", "achieved": 1, "unlocktime": None},
            {"apiname": "TEXT_FLAG", "achieved": "0", "unlocktime": 1},
            {"apiname": 5, "achieved": 1, "unlocktime": 1},
            "not an object",
        ],
    )
    await sync_steam_library(steam_user)

    await _sync_achievements(steam_user)

    [game] = _progression(steam_user)["results"]
    assert (game["num_achievements"], game["num_unlocked"]) == (3, 2)
    assert game["earned_achievements"] == [
        {"api_name": "GOOD", "unlock_time": 1_700_000_000},
        {"api_name": "BAD_TIME", "unlock_time": 0},
    ]
    UserSchema.model_validate(_reload(steam_user))


def test_linking_another_account_or_unlinking_drops_the_progression(steam_user: User):
    stored = {"total": 1, "results": []}
    db_user_handler.update_user(steam_user.id, {"steam_progression": stored})

    link_steam_profile(steam_user, steam_player_summary(STEAM_ID))
    assert _progression(steam_user) == stored

    link_steam_profile(
        _reload(steam_user), steam_player_summary("76561197960265728", "Other")
    )
    assert _progression(steam_user) == {}

    db_user_handler.update_user(steam_user.id, {"steam_progression": stored})
    unlink_steam_profile(_reload(steam_user))
    assert _progression(steam_user) == {}


@pytest.mark.parametrize(
    ("total", "unlocked", "expected"),
    [(2, 2, True), (2, 1, False), (0, 0, False)],
)
def test_a_game_is_completed_only_with_every_achievement(
    total: int, unlocked: int, expected: bool
):
    game: SteamUserGameProgression = {
        "rom_steam_id": 220,
        "rtime_last_played": None,
        "playtime_forever": 1,
        "num_achievements": total,
        "num_unlocked": unlocked,
        "earned_achievements": [],
    }
    assert is_steam_game_completed(game) is expected
