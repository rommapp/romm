import pytest
from tests.factories import make_platform

from handler.filesystem import fs_platform_handler
from utils.platforms import get_filesystem_platforms, get_supported_platforms


def test_supported_platform_not_shadowed_by_variant() -> None:
    """A variant/alias folder bound to a parent slug must not shadow the parent.

    Regression for the bug where adding an "fbneo" folder as a variant of
    "arcade" renamed the Arcade platform to "FBneo" in the platform picker.
    """
    # Canonical Arcade platform (folder name matches the slug).
    make_platform("arcade", name="Arcade")
    # Variant folder resolved to the same slug during scan.
    make_platform("arcade", name="FBneo", fs_slug="fbneo")

    supported = get_supported_platforms()
    arcade = next(p for p in supported if p.slug == "arcade")

    assert arcade.name == "Arcade"
    assert arcade.fs_slug == "arcade"


def test_supported_platform_keeps_tgdb_id_from_tgdb() -> None:
    """The TGDB platform ID must survive the metadata merge.

    Regression for the tgdb_id fallback chain missing the TGDB handler
    itself: MobyGames platforms never carry a tgdb_id and the Hasheous
    platform list has no TGDB mappings, so every unmatched platform was
    reported with tgdb_id=None even when TGDB knows the platform.
    """
    supported = get_supported_platforms()
    threedo = next(p for p in supported if p.slug == "3do")

    # TGDB maps the 3DO platform to ID 25.
    assert threedo.tgdb_id == 25


async def test_filesystem_platform_resolves_frontend_folder_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Batocera or ES-DE folder name is listed under the RomM platform it maps to."""

    async def fake_get_platforms() -> list[str]:
        return ["gamecube"]

    monkeypatch.setattr(fs_platform_handler, "get_platforms", fake_get_platforms)

    platforms = await get_filesystem_platforms()

    assert [(p.fs_slug, p.slug) for p in platforms] == [("gamecube", "ngc")]


def test_supported_platform_sharing_ss_id_keeps_its_own_name() -> None:
    """A platform sharing a ScreenScraper system ID must not take its sibling's name."""
    supported = {p.slug: p for p in get_supported_platforms()}

    assert supported["c128"].name == "Commodore 128"
    assert supported["videopac-g7400"].name == "Videopac+ G7400"


def test_scanned_platform_carries_other_providers_names() -> None:
    make_platform("genesis", name="Sega Mega Drive/Genesis")

    genesis = next(p for p in get_supported_platforms() if p.slug == "genesis")

    assert genesis.id != -1
    assert "Megadrive" in genesis.alternative_names
