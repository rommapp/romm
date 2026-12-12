"""The play status filter: a rom without a status matches only the no-status value."""

from typing import Any

import pytest
from tests.factories import make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.roms.rom_filters import FilterLogic, RomFilterParams
from models.platform import Platform
from models.rom import RomUserStatus
from models.user import User

# What the user has saved about each rom. None means the user has no row for that rom.
LIBRARY: dict[str, dict[str, Any] | None] = {
    "untouched": None,
    "rated": {"rating": 3},
    "finished": {"status": RomUserStatus.FINISHED},
    "retired": {"status": RomUserStatus.RETIRED},
    "playing": {"now_playing": True},
    "hidden": {"hidden": True},
}


@pytest.fixture
def library(platform: Platform, admin_user: User) -> User:
    for position, (name, saved) in enumerate(LIBRARY.items()):
        rom = make_rom(platform, name, igdb_id=position + 1)
        if saved is not None:
            rom_user = db_rom_handler.add_rom_user(rom.id, admin_user.id)
            db_rom_handler.update_rom_user(rom_user.id, saved)
    return admin_user


def _names(user: User, filters: RomFilterParams) -> set[str]:
    query, sort_key = db_rom_handler.get_roms_query(user_id=user.id)
    query = db_rom_handler.filter_roms(
        query=query,
        filters=filters,
        sort_key=sort_key,
        user_id=user.id,
        visibility=UNRESTRICTED,
        include_related=False,
    )
    ids = db_rom_handler.get_rom_id_index(query=query)
    return {str(rom.name) for rom in db_rom_handler.get_roms_by_ids(ids)}


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    ("statuses", "logic", "expected"),
    [
        (["finished"], "any", {"finished"}),
        (["finished"], "none", {"untouched", "rated", "retired", "playing"}),
        (["finished", "retired"], "none", {"untouched", "rated", "playing"}),
        (["finished", "now_playing"], "none", {"untouched", "rated", "retired"}),
        (["finished", "retired"], "all", set()),
        # Naming the hidden status lets hidden roms through the filter.
        (["hidden"], "none", {"untouched", "rated", "finished", "retired", "playing"}),
        (["finished", "hidden"], "none", {"untouched", "rated", "retired", "playing"}),
        # An unknown status matches nothing rather than failing the enum cast.
        (["unknown"], "any", set()),
        (["finished", "unknown"], "any", {"finished"}),
        (["unknown"], "none", {"untouched", "rated", "finished", "retired", "playing"}),
        (["FINISHED"], "any", {"finished"}),
        # No status matches both a missing rom_user row and a row with a NULL status.
        (["no_status"], "any", {"untouched", "rated", "playing"}),
        (["no_status"], "none", {"finished", "retired"}),
        (
            ["no_status", "finished"],
            "any",
            {"untouched", "rated", "finished", "playing"},
        ),
        (["no_status", "now_playing"], "all", {"playing"}),
        (["no_status", "hidden"], "any", {"untouched", "rated", "playing", "hidden"}),
    ],
)
def test_each_logic_counts_a_missing_status_as_no_match(
    library: User,
    statuses: list[str],
    logic: FilterLogic,
    expected: set[str],
    grouped: bool,
) -> None:
    filters = RomFilterParams(
        statuses=statuses, statuses_logic=logic, group_by_meta_id=grouped
    )

    assert _names(library, filters) == expected


def test_grouped_none_picks_the_version_without_a_status(
    platform: Platform, admin_user: User
) -> None:
    # The finished copy sorts first by name, so this fails if the group picks its version before filtering.
    finished = make_rom(platform, "a finished copy", igdb_id=1)
    make_rom(platform, "b untouched copy", igdb_id=1)
    rom_user = db_rom_handler.add_rom_user(finished.id, admin_user.id)
    db_rom_handler.update_rom_user(rom_user.id, {"status": RomUserStatus.FINISHED})
    filters = RomFilterParams(
        statuses=["finished"], statuses_logic="none", group_by_meta_id=True
    )

    assert _names(admin_user, filters) == {"b untouched copy"}
