"""Which platforms an unmatched scan retries IGDB on."""

from unittest.mock import AsyncMock, patch

import pytest
from tests.factories import make_platform
from tests.handler.scan_stubs import add_rom, run_scan

from adapters.services.igdb import IGDB_PLATFORM_LIST
from handler.metadata.igdb_handler import IGDBRom
from handler.scan.sources import MetadataSource, ScanType
from utils.platform_slugs import UniversalPlatformSlug as UPS

ARCADE_IGDB_ID = IGDB_PLATFORM_LIST[UPS.ARCADE]["id"]


async def _unmatched_scan(slug: str) -> AsyncMock:
    platform = make_platform(slug, id=1, igdb_id=ARCADE_IGDB_ID)
    rom = add_rom(platform, "mvsc2.zip", "mvsc2")
    lookup = AsyncMock(return_value=IGDBRom(igdb_id=None))

    with patch("handler.scan.lookups.meta_igdb_handler.get_rom", new=lookup):
        await run_scan(
            platform,
            rom,
            scan_type=ScanType.UNMATCHED,
            metadata_sources=[MetadataSource.IGDB],
        )
    return lookup


@pytest.mark.parametrize("slug", [UPS.ARCADE, UPS.MAME, UPS.NAOMI, UPS.MODEL2])
async def test_an_arcade_platform_is_retried_under_arcade(slug: UPS) -> None:
    lookup = await _unmatched_scan(slug)

    lookup.assert_awaited_once()


async def test_a_platform_igdb_does_not_list_is_skipped() -> None:
    lookup = await _unmatched_scan(UPS.TAITO_X_55)

    lookup.assert_not_awaited()
