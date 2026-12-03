from unittest.mock import AsyncMock

import httpx2
import pytest
import pytest_asyncio

from adapters.services.screenscraper import SS_DEFAULT_MAX_THREADS
from utils.context import ctx_httpx_client
from utils.rate_limiter import ConcurrencyLimiter


@pytest.fixture(autouse=True)
def disable_metadata_rate_limiters(monkeypatch):
    """Neutralize the pre-emptive rate limiters during tests."""
    for module in (
        "adapters.services.igdb",
        "adapters.services.mobygames",
        "adapters.services.retroachievements",
        "adapters.services.steam",
    ):
        mod = __import__(module, fromlist=["_rate_limiter"])
        monkeypatch.setattr(mod._rate_limiter, "acquire", AsyncMock())

    # Swap in a fresh instance of the concurrency limiter for each test
    monkeypatch.setattr(
        "adapters.services.screenscraper._concurrency_limiter",
        ConcurrencyLimiter(SS_DEFAULT_MAX_THREADS),
    )


@pytest_asyncio.fixture
async def real_httpx_client():
    """Route the shared client to a real one, for the VCR integration tests."""
    async with httpx2.AsyncClient() as client:
        token = ctx_httpx_client.set(client)
        try:
            yield client
        finally:
            ctx_httpx_client.reset(token)
