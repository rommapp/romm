from collections.abc import AsyncIterator

import httpx2
import pytest
import pytest_asyncio
from fastapi import HTTPException, status
from tests.adapters.services.scripted_server import (
    DISCONNECT,
    ScriptedServer,
    scripted_server,
)

from adapters.services import arcadedb, response_validation
from adapters.services.arcadedb import ArcadeDBService
from utils.context import ctx_httpx_client, set_context_var

ENDPOINT = "service_scraper.php"


@pytest.fixture(autouse=True)
def unpaused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(arcadedb, "_paused_until", 0.0)
    monkeypatch.setattr(arcadedb._rate_limiter, "_next_slot", 0.0)


@pytest_asyncio.fixture
async def server() -> AsyncIterator[tuple[ScriptedServer, ArcadeDBService]]:
    async with scripted_server("") as (fake, url):
        yield fake, ArcadeDBService(base_url=f"{url}/{ENDPOINT}")


async def test_query_mame_returns_the_requested_set(server):
    fake, service = server
    fake.replies[ENDPOINT] = [
        (
            200,
            {
                "release": 6,
                "result": [{"game_name": "sf2ce", "title": "Street Fighter II'"}],
            },
        )
    ]

    game = await service.query_mame("sf2ce")

    assert game == {"game_name": "sf2ce", "title": "Street Fighter II'"}
    [request] = fake.requests
    assert dict(request.url.params) == {"ajax": "query_mame", "game_name": "sf2ce"}
    assert request.headers["User-Agent"].startswith("RomM/")


async def test_query_mame_ignores_a_result_for_another_set(server):
    fake, service = server
    fake.replies[ENDPOINT] = [(200, {"release": 6, "result": [{"game_name": "sf2"}]})]

    assert await service.query_mame("sf2ce") is None


@pytest.mark.parametrize("status_code", [400, 404])
async def test_query_mame_reads_an_unknown_set_as_no_match(server, status_code):
    fake, service = server
    fake.replies[ENDPOINT] = [(status_code, {})]

    assert await service.query_mame("notaset") is None


@pytest.mark.parametrize(
    "status_code, pause",
    [
        (509, arcadedb.ARCADEDB_BANDWIDTH_PAUSE_SECONDS),
        (503, arcadedb.ARCADEDB_MAINTENANCE_PAUSE_SECONDS),
    ],
)
async def test_query_mame_pauses_after_the_service_refuses(
    server, status_code, pause, monkeypatch: pytest.MonkeyPatch
):
    fake, service = server
    monkeypatch.setattr("adapters.services.arcadedb.time.monotonic", lambda: 1000.0)
    fake.replies[ENDPOINT] = [(status_code, {})]

    with pytest.raises(HTTPException) as exc_info:
        await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert arcadedb._paused_until == 1000.0 + pause

    with pytest.raises(HTTPException):
        await service.query_mame("pacman")
    assert len(fake.requests) == 1


@pytest.mark.parametrize("body", [b'{"release": 6, "res', b"<html>Error</html>"])
async def test_query_mame_raises_on_an_unreadable_reply(server, body):
    fake, service = server
    fake.replies[ENDPOINT] = [(200, body)]

    with pytest.raises(HTTPException) as exc_info:
        await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_query_mame_raises_on_a_reply_that_is_not_an_object(
    server, monkeypatch: pytest.MonkeyPatch
):
    fake, service = server
    # Tests raise on any drift by default; production logs it and reads on.
    monkeypatch.setattr(response_validation, "RAISE_ON_MISMATCH", False)
    fake.replies[ENDPOINT] = [(200, b"[]")]

    with pytest.raises(HTTPException) as exc_info:
        await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_query_mame_raises_on_another_error_status(server):
    fake, service = server
    fake.replies[ENDPOINT] = [(500, {})]

    with pytest.raises(HTTPException) as exc_info:
        await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_query_mame_raises_when_the_connection_drops(server):
    fake, service = server
    # send_request resends a GET once on a dropped connection.
    fake.replies[ENDPOINT] = [DISCONNECT, DISCONNECT]

    with pytest.raises(HTTPException) as exc_info:
        await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_query_mame_raises_when_the_service_is_unreachable():
    service = ArcadeDBService(base_url="http://127.0.0.1:9/service_scraper.php")
    async with httpx2.AsyncClient() as client:
        async with set_context_var(ctx_httpx_client, client):
            with pytest.raises(HTTPException) as exc_info:
                await service.query_mame("sf2ce")
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer", True),
        ("https://adb.arcadeitalia.net.evil.example/flyer.png", False),
        ("https://images.igdb.com/cover.png", False),
        (None, False),
    ],
)
def test_is_arcadedb_url(url, expected):
    assert arcadedb.is_arcadedb_url(url) is expected


async def test_media_download_slot_holds_the_request_slot():
    async with arcadedb.media_download_slot(
        "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer"
    ):
        assert arcadedb._one_at_a_time.in_flight == 1
    assert arcadedb._one_at_a_time.in_flight == 0


async def test_media_download_slot_passes_other_hosts_through():
    async with arcadedb.media_download_slot("https://images.igdb.com/cover.png"):
        assert arcadedb._one_at_a_time.in_flight == 0


async def test_media_download_slot_refuses_while_paused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("adapters.services.arcadedb.time.monotonic", lambda: 1000.0)
    monkeypatch.setattr(arcadedb, "_paused_until", 1001.0)

    with pytest.raises(arcadedb.ArcadeDBPausedError):
        async with arcadedb.media_download_slot(
            "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer"
        ):
            pytest.fail("a paused slot must not be entered")
    assert arcadedb._one_at_a_time.in_flight == 0


@pytest.mark.parametrize(
    "status_code, pause",
    [
        (509, arcadedb.ARCADEDB_BANDWIDTH_PAUSE_SECONDS),
        (503, arcadedb.ARCADEDB_MAINTENANCE_PAUSE_SECONDS),
    ],
)
async def test_media_download_slot_pauses_after_a_refused_download(
    server, status_code, pause, monkeypatch: pytest.MonkeyPatch
):
    fake, service = server
    monkeypatch.setattr("adapters.services.arcadedb.time.monotonic", lambda: 1000.0)

    async with arcadedb.media_download_slot(
        "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer"
    ) as report_status:
        report_status(status_code)
    assert arcadedb._paused_until == 1000.0 + pause

    with pytest.raises(HTTPException):
        await service.query_mame("pacman")
    assert fake.requests == []


async def test_media_download_slot_ignores_statuses_from_other_hosts():
    async with arcadedb.media_download_slot(
        "https://images.igdb.com/cover.png"
    ) as report_status:
        report_status(509)
    assert arcadedb._paused_until == 0.0
