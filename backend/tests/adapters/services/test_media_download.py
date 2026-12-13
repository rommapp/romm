import pytest

from adapters.services import arcadedb, screenscraper
from adapters.services.media_download import media_download_slot
from handler.redis_handler import sync_cache

ARCADEDB_FLYER = "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer"


@pytest.fixture(autouse=True)
def unpaused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(arcadedb._rate_limiter, "_next_slot", 0.0)
    sync_cache.delete(arcadedb.ARCADEDB_PAUSE_KEY)
    yield
    sync_cache.delete(arcadedb.ARCADEDB_PAUSE_KEY)


async def test_other_hosts_pass_through_with_the_default_timeout():
    async with media_download_slot("https://images.igdb.com/cover.png") as slot:
        assert slot.timeout == screenscraper.SS_DEFAULT_MEDIA_TIMEOUT
        assert await slot.report_status(509) is False
    assert not sync_cache.exists(arcadedb.ARCADEDB_PAUSE_KEY)


async def test_an_arcadedb_download_holds_its_slot_and_reports_a_refusal():
    async with media_download_slot(ARCADEDB_FLYER) as slot:
        assert arcadedb._one_at_a_time.in_flight == 1
        assert await slot.report_status(509) is True
    assert arcadedb._one_at_a_time.in_flight == 0
    assert sync_cache.exists(arcadedb.ARCADEDB_PAUSE_KEY)
