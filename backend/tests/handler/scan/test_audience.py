"""A scan's events reach only the users who can see what they describe."""

from unittest.mock import AsyncMock

import pytest
from tests.auth_helpers import hide

from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.scan.audience import ScanAudience
from handler.socket_handler import user_room
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom, RomVisibility
from models.user import User

ADMIN, HIDES_ROM, HIDES_PLATFORM, TEEN = 1, 2, 3, 4
HIDDEN_ROM_ID, HIDDEN_PLATFORM_ID = 10, 20


@pytest.fixture
def socket_manager() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def audience(socket_manager: AsyncMock) -> ScanAudience:
    return ScanAudience(
        socket_manager,
        {
            ADMIN: UNRESTRICTED,
            HIDES_ROM: RomVisibilityFilter(hidden_rom_ids=frozenset({HIDDEN_ROM_ID})),
            HIDES_PLATFORM: RomVisibilityFilter(
                hidden_platform_ids=frozenset({HIDDEN_PLATFORM_ID})
            ),
            TEEN: RomVisibilityFilter(age_limit=13),
        },
    )


def _sent(socket_manager: AsyncMock) -> list[tuple[str, object, set[str]]]:
    return [
        (call.args[0], call.args[1], set(call.kwargs["to"]))
        for call in socket_manager.emit.await_args_list
    ]


@pytest.mark.parametrize(
    ("rom", "audience_ids"),
    [
        (RomVisibility(id=1, platform_id=1, min_age=None), {1, 2, 3, 4}),
        (RomVisibility(id=HIDDEN_ROM_ID, platform_id=1, min_age=None), {1, 3, 4}),
        (RomVisibility(id=1, platform_id=HIDDEN_PLATFORM_ID, min_age=6), {1, 2, 4}),
        (RomVisibility(id=1, platform_id=1, min_age=17), {1, 2, 3}),
    ],
    ids=["visible", "hidden-rom", "hidden-platform", "over-age"],
)
async def test_a_rom_reaches_only_the_users_who_can_see_it(
    audience: ScanAudience,
    socket_manager: AsyncMock,
    rom: RomVisibility,
    audience_ids: set[int],
) -> None:
    await audience.emit_rom("scan:scanning_rom", {"id": rom.id}, rom)

    assert _sent(socket_manager) == [
        ("scan:scanning_rom", {"id": rom.id}, {user_room(i) for i in audience_ids})
    ]


@pytest.mark.parametrize(
    ("rated_min_age", "teen_sees_rated"), [(10, True), (17, False)]
)
async def test_an_identifying_rom_waits_for_its_rating_for_age_ruled_users(
    audience: ScanAudience,
    socket_manager: AsyncMock,
    rated_min_age: int,
    teen_sees_rated: bool,
) -> None:
    """Users without an age rule get both events; the TEEN user gets only a rated one in range."""
    await audience.emit_rom(
        "scan:scanning_rom",
        "identifying",
        RomVisibility(id=1, platform_id=1, min_age=None),
        rating_pending=True,
    )
    await audience.emit_rom(
        "scan:scanning_rom",
        "identified",
        RomVisibility(id=1, platform_id=1, min_age=rated_min_age),
    )

    others = {user_room(i) for i in (ADMIN, HIDES_ROM, HIDES_PLATFORM)}
    assert _sent(socket_manager) == [
        ("scan:scanning_rom", "identifying", others),
        (
            "scan:scanning_rom",
            "identified",
            others | {user_room(TEEN)} if teen_sees_rated else others,
        ),
    ]


async def test_a_pending_rating_already_known_is_routed_by_it(
    audience: ScanAudience, socket_manager: AsyncMock
) -> None:
    await audience.emit_rom(
        "scan:scanning_rom",
        {},
        RomVisibility(id=1, platform_id=1, min_age=6),
        rating_pending=True,
    )

    [(_, _, rooms)] = _sent(socket_manager)
    assert user_room(TEEN) in rooms


async def test_a_platform_skips_the_users_it_is_hidden_from(
    audience: ScanAudience, socket_manager: AsyncMock
) -> None:
    await audience.emit_platform("scan:scanning_platform", {}, HIDDEN_PLATFORM_ID)
    await audience.emit_platform("scan:scanning_platform", {}, 1)

    assert [rooms for _, _, rooms in _sent(socket_manager)] == [
        {user_room(i) for i in (ADMIN, HIDES_ROM, TEEN)},
        {user_room(i) for i in (ADMIN, HIDES_ROM, HIDES_PLATFORM, TEEN)},
    ]


async def test_a_summary_is_redacted_for_users_with_hidden_entries(
    audience: ScanAudience, socket_manager: AsyncMock
) -> None:
    await audience.emit_summary("scan:done", {"new_roms": 3}, {"new_roms": 0})

    assert _sent(socket_manager) == [
        ("scan:done", {"new_roms": 3}, {user_room(ADMIN)}),
        (
            "scan:done",
            {"new_roms": 0},
            {user_room(i) for i in (HIDES_ROM, HIDES_PLATFORM, TEEN)},
        ),
    ]


async def test_an_event_nobody_may_see_is_not_broadcast(
    socket_manager: AsyncMock,
) -> None:
    """An emit with an empty room list would reach every socket."""
    audience = ScanAudience(
        socket_manager,
        {HIDES_ROM: RomVisibilityFilter(hidden_rom_ids=frozenset({HIDDEN_ROM_ID}))},
    )

    await audience.emit_rom(
        "scan:scanning_rom",
        {},
        RomVisibility(id=HIDDEN_ROM_ID, platform_id=1, min_age=None),
    )
    await audience.emit_summary("scan:done", {}, {})

    assert _sent(socket_manager) == [("scan:done", {}, {user_room(HIDES_ROM)})]


async def test_reload_picks_up_a_hide_added_mid_scan(
    admin_user: User,
    viewer_user: User,
    platform: Platform,
    rom: Rom,
    socket_manager: AsyncMock,
) -> None:
    audience = ScanAudience.load(socket_manager)
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    await audience.emit_rom("scan:scanning_rom", {}, rom)
    audience.reload()
    await audience.emit_rom("scan:scanning_rom", {}, rom)

    assert [rooms for _, _, rooms in _sent(socket_manager)] == [
        {user_room(admin_user.id), user_room(viewer_user.id)},
        {user_room(admin_user.id)},
    ]
