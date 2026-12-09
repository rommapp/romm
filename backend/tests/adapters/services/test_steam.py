import http
import json
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
import yarl
from fastapi import HTTPException, status
from tests.adapters.services.scripted_server import status_error

from adapters.services.steam import (
    STEAM_HEADER_IMAGE_URL,
    STEAM_LIBRARY_CAPSULE_URL,
    SteamService,
    SteamWebApiService,
)


def _response(json_body: object) -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.content = json.dumps(json_body).encode()
    return response


@pytest.fixture(autouse=True)
def no_backoff_sleep() -> Iterator[None]:
    with patch("adapters.services.provider_http.asyncio.sleep", new_callable=AsyncMock):
        yield


@pytest.fixture
def session() -> Iterator[AsyncMock]:
    mock_session = AsyncMock()
    with patch("adapters.services.provider_http.ctx_httpx_client") as mock_ctx:
        mock_ctx.get.return_value = mock_session
        yield mock_session


async def test_search_apps_returns_items(session: AsyncMock) -> None:
    session.request.return_value = _response(
        {"total": 1, "items": [{"type": "app", "name": "Portal", "id": 400}]}
    )

    items = await SteamService().search_apps("portal")

    assert items == [{"type": "app", "name": "Portal", "id": 400}]
    assert "storesearch" in str(session.request.await_args.args[1])


async def test_search_apps_handles_empty_payload(session: AsyncMock) -> None:
    session.request.return_value = _response({"total": 0, "items": []})

    assert await SteamService().search_apps("nothing at all") == []


async def test_get_app_details_unwraps_envelope(session: AsyncMock) -> None:
    session.request.return_value = _response(
        {
            "400": {
                "success": True,
                "data": {"type": "game", "name": "Portal", "steam_appid": 400},
            }
        }
    )

    details = await SteamService().get_app_details(400)

    expected: dict[str, object] = {"type": "game", "name": "Portal", "steam_appid": 400}
    assert details == expected


async def test_get_app_details_unwraps_envelope_keyed_by_another_id(
    session: AsyncMock,
) -> None:
    """Steam keys some apps' details by a DLC ID instead of the requested one."""
    session.request.return_value = _response(
        {
            "662290": {
                "success": True,
                "data": {"type": "game", "name": "140", "steam_appid": 242820},
            }
        }
    )

    details = await SteamService().get_app_details(242820)

    assert details == {"type": "game", "name": "140", "steam_appid": 242820}


async def test_get_app_details_rejects_envelope_for_another_app(
    session: AsyncMock,
) -> None:
    session.request.return_value = _response(
        {
            "662290": {
                "success": True,
                "data": {"type": "dlc", "name": "DLC", "steam_appid": 662290},
            }
        }
    )

    assert await SteamService().get_app_details(242820) is None


@pytest.mark.usefixtures("lenient")
async def test_get_app_details_rejects_a_sole_value_that_is_not_an_envelope(
    session: AsyncMock,
) -> None:
    session.request.return_value = _response({"error": "unavailable"})

    assert await SteamService().get_app_details(242820) is None


async def test_get_app_details_returns_none_on_unsuccessful_envelope(
    session: AsyncMock,
) -> None:
    """Steam reports an unknown or region-locked app as success: false."""
    session.request.return_value = _response({"400": {"success": False}})

    assert await SteamService().get_app_details(400) is None


async def test_request_retries_once_after_rate_limit(session: AsyncMock) -> None:
    session.request.side_effect = [
        status_error(http.HTTPStatus.TOO_MANY_REQUESTS),
        _response({"total": 0, "items": []}),
    ]

    assert await SteamService().search_apps("portal") == []
    assert session.request.await_count == 2


async def test_request_gives_up_after_repeated_rate_limits(session: AsyncMock) -> None:
    session.request.side_effect = status_error(http.HTTPStatus.TOO_MANY_REQUESTS)

    assert await SteamService().search_apps("portal") == []
    assert session.request.await_count == 3


async def test_request_swallows_other_status_errors(session: AsyncMock) -> None:
    """A storefront hiccup must not abort the surrounding scan."""
    session.request.side_effect = status_error(http.HTTPStatus.INTERNAL_SERVER_ERROR)

    assert await SteamService().get_app_details(400) is None
    assert session.request.await_count == 1


async def test_request_degrades_when_the_body_is_not_a_mapping(
    session: AsyncMock,
) -> None:
    """A throttled storefront answers 200 with a bare `null`."""
    session.request.return_value = _response(None)

    assert await SteamService().get_app_details(400) is None
    assert await SteamService().search_apps("portal") == []


async def test_request_raises_on_connection_error(session: AsyncMock) -> None:
    session.request.side_effect = httpx2.ConnectError("refused")

    with pytest.raises(HTTPException) as exc_info:
        await SteamService().search_apps("portal")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_get_app_details_passes_filters(session: AsyncMock) -> None:
    session.request.return_value = _response(
        {
            "220": {
                "success": True,
                "data": {"type": "game", "name": "Half-Life 2", "steam_appid": 220},
            }
        }
    )

    await SteamService().get_app_details(220, filters="basic")

    await_args = session.request.await_args
    assert await_args is not None
    assert "filters=basic" in str(await_args.args[1])


async def test_library_capsule_url_when_the_cdn_serves_one(session: AsyncMock) -> None:
    session.request.return_value = MagicMock(status_code=http.HTTPStatus.OK)

    url = await SteamService().get_library_capsule_url(400)

    assert url == STEAM_LIBRARY_CAPSULE_URL.format(app_id=400)


async def test_library_capsule_url_is_none_when_missing(session: AsyncMock) -> None:
    session.request.return_value = MagicMock(status_code=http.HTTPStatus.NOT_FOUND)

    assert await SteamService().get_library_capsule_url(400) is None


async def test_library_capsule_url_is_none_when_the_probe_fails(
    session: AsyncMock,
) -> None:
    """A CDN hiccup must fall through to the caller's header-image fallback."""
    session.request.side_effect = httpx2.ConnectError("refused")

    assert await SteamService().get_library_capsule_url(400) is None


async def test_header_image_url_when_the_cdn_serves_one(session: AsyncMock) -> None:
    session.request.return_value = MagicMock(status_code=http.HTTPStatus.OK)

    url = await SteamService().get_header_image_url(400)

    assert url == STEAM_HEADER_IMAGE_URL.format(app_id=400)


async def test_header_image_url_is_none_when_missing(session: AsyncMock) -> None:
    session.request.return_value = MagicMock(status_code=http.HTTPStatus.NOT_FOUND)

    assert await SteamService().get_header_image_url(400) is None


async def test_get_schema_achievements_returns_the_schema_list(
    session: AsyncMock,
) -> None:
    achievement = {
        "name": "PORTAL_GET_PORTALGUNS",
        "defaultvalue": 0,
        "displayName": "Lab Rat",
        "hidden": 0,
        "description": "Maintain a portal",
        "icon": "https://cdn.example/apps/400/a.jpg",
        "icongray": "https://cdn.example/apps/400/b.jpg",
    }
    session.request.return_value = _response(
        {
            "game": {
                "gameName": "Portal",
                "gameVersion": "4",
                "availableGameStats": {"achievements": [achievement]},
            }
        }
    )

    assert await SteamWebApiService().get_schema_achievements(400) == [achievement]
    url = yarl.URL(session.request.await_args.args[1])
    assert url.path == "/ISteamUserStats/GetSchemaForGame/v2/"
    assert url.query["appid"] == "400"
    assert "key" not in url.query


async def test_get_schema_achievements_is_empty_for_an_app_without_stats(
    session: AsyncMock,
) -> None:
    session.request.return_value = _response({"game": {}})

    assert await SteamWebApiService().get_schema_achievements(400) == []


async def test_get_global_achievement_percentages(session: AsyncMock) -> None:
    entries = [{"name": "PORTAL_GET_PORTALGUNS", "percent": "80.9"}]
    session.request.return_value = _response(
        {"achievementpercentages": {"achievements": entries}}
    )

    assert await SteamWebApiService().get_global_achievement_percentages(400) == entries
    url = yarl.URL(session.request.await_args.args[1])
    assert url.query["gameid"] == "400"


async def test_web_api_response_source_names_the_method(session: AsyncMock) -> None:
    session.request.return_value = _response({"game": {}})

    with patch("adapters.services.steam.parse_response", return_value=None) as parse:
        await SteamWebApiService().get_schema_achievements(400)

    assert parse.call_args.kwargs["source"] == "Steam Web API GetSchemaForGame"


async def test_web_api_sends_the_key_apart_from_the_url(session: AsyncMock) -> None:
    """The key rides in `params`, so the URL that gets logged never carries it."""
    session.request.return_value = _response({"game": {}})

    with patch("adapters.services.steam.STEAM_API_KEY", "secret"):
        await SteamWebApiService().get_schema_achievements(400)

    assert session.request.await_args.kwargs["params"] == {"key": "secret"}
    assert "secret" not in str(session.request.await_args.args[1])


async def test_web_api_error_status_degrades_to_no_achievements(
    session: AsyncMock,
) -> None:
    """A rejected key or a game without stats must not abort the scan."""
    session.request.side_effect = status_error(http.HTTPStatus.FORBIDDEN)

    assert await SteamWebApiService().get_schema_achievements(400) == []
    assert session.request.await_count == 1


async def test_web_api_truncated_body_degrades_to_no_achievements(
    session: AsyncMock,
) -> None:
    session.request.side_effect = httpx2.ReadError("payload not completed")

    assert await SteamWebApiService().get_schema_achievements(400) == []


async def test_web_api_connection_failure_degrades_to_no_achievements(
    session: AsyncMock,
) -> None:
    """An optional extra must not fail the storefront match it enriches."""
    session.request.side_effect = httpx2.ConnectError("refused")

    assert await SteamWebApiService().get_schema_achievements(400) == []
    assert await SteamWebApiService().get_global_achievement_percentages(400) == []
