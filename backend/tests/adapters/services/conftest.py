from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import httpx2
import pytest
import pytest_asyncio

from adapters.services.screenscraper import SS_DEFAULT_MAX_THREADS
from utils.context import ctx_httpx_client, set_context_var
from utils.rate_limiter import ConcurrencyLimiter


@pytest.fixture(autouse=True)
def disable_metadata_rate_limiters(monkeypatch: pytest.MonkeyPatch) -> None:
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
async def real_httpx_client() -> AsyncIterator[httpx2.AsyncClient]:
    """Make a real httpx2 client the shared client, so VCR can record and replay its requests."""
    async with httpx2.AsyncClient() as client:
        async with set_context_var(ctx_httpx_client, client):
            yield client
