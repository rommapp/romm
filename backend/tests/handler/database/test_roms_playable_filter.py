"""The `playable` filter over the platforms an in-browser player runs."""

import pytest
from tests.factories import make_platform, make_rom

from handler.database import db_rom_handler
from models.user import User


@pytest.mark.parametrize("slug", ["z-machine", "glulx", "hugo", "tads"])
def test_interactive_fiction_is_playable(slug: str, admin_user: User):
    story = make_rom(make_platform(slug), "story")
    other = make_rom(make_platform("ps5"), "other")

    def matches(playable: bool) -> set[int]:
        roms = db_rom_handler.get_roms_scalar(user_id=admin_user.id, playable=playable)
        return {rom.id for rom in roms}

    assert matches(True) == {story.id}
    assert matches(False) == {other.id}
