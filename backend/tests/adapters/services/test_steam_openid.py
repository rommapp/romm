from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.factories import STEAM_ID

from adapters.services.steam import STEAM_OPENID_ENDPOINT, SteamOpenIDService

CLAIMED_ID = f"https://steamcommunity.com/openid/id/{STEAM_ID}"
RETURN_TO = "https://romm.example/api/users/1/steam/callback?state=abc"
SIGNED = "signed,op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle"


def _response(body: str) -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.text = body
    return response


def _assertion(**overrides: str) -> dict[str, str]:
    """A positive assertion as Steam sends it back, signed for RETURN_TO."""
    return {
        "openid.mode": "id_res",
        "openid.op_endpoint": STEAM_OPENID_ENDPOINT,
        "openid.claimed_id": CLAIMED_ID,
        "openid.return_to": RETURN_TO,
        "openid.signed": SIGNED,
        **overrides,
    }


@pytest.fixture
def session():
    mock_session = AsyncMock()
    with patch("adapters.services.provider_http.ctx_httpx_client") as mock_ctx:
        mock_ctx.get.return_value = mock_session
        yield mock_session


def test_the_login_url_asks_steam_to_pick_the_identity():
    url = SteamOpenIDService().login_url(
        return_to=RETURN_TO, realm="https://romm.example"
    )

    assert url.startswith("https://steamcommunity.com/openid/login?")
    assert "openid.mode=checkid_setup" in url
    assert "identifier_select" in url


async def test_an_assertion_steam_signs_yields_its_steam_id(session: AsyncMock):
    session.request.return_value = _response(
        "ns:http://specs.openid.net/auth/2.0\nis_valid:true\n"
    )

    steam_id = await SteamOpenIDService().verify(_assertion(), return_to=RETURN_TO)

    assert steam_id == STEAM_ID
    # Steam is asked to check its own signature, never taken at its word.
    call = session.request.await_args
    assert call is not None
    assert call.kwargs["data"]["openid.mode"] == "check_authentication"


async def test_an_assertion_steam_rejects_yields_nothing(session: AsyncMock):
    session.request.return_value = _response("is_valid:false\n")

    assert await SteamOpenIDService().verify(_assertion(), return_to=RETURN_TO) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"openid.return_to": "https://elsewhere.example/openid/return"},
        {"openid.return_to": f"{RETURN_TO}x"},
        {"openid.signed": "signed,op_endpoint,claimed_id,identity"},
        {"openid.op_endpoint": "https://evil.example/openid/login"},
        {"openid.signed": "signed,claimed_id,identity,return_to"},
    ],
)
async def test_an_assertion_for_another_return_url_is_not_sent_to_steam(
    overrides: dict[str, str], session: AsyncMock
):
    session.request.return_value = _response("is_valid:true\n")

    steam_id = await SteamOpenIDService().verify(
        _assertion(**overrides), return_to=RETURN_TO
    )

    assert steam_id is None
    session.request.assert_not_awaited()


@pytest.mark.parametrize(
    "claimed_id",
    [
        "https://evil.example/openid/id/76561197960287930",
        "https://steamcommunity.com/openid/id/gabe",
        "https://steamcommunity.com/openid/id/123",
        "",
    ],
)
async def test_a_claimed_id_that_is_not_steams_yields_nothing(
    claimed_id: str, session: AsyncMock
):
    session.request.return_value = _response("is_valid:true\n")

    assert (
        await SteamOpenIDService().verify(
            _assertion(**{"openid.claimed_id": claimed_id}), return_to=RETURN_TO
        )
        is None
    )


async def test_a_query_without_openid_params_is_not_sent_to_steam(session: AsyncMock):
    assert (
        await SteamOpenIDService().verify({"state": "abc"}, return_to=RETURN_TO) is None
    )

    session.request.assert_not_awaited()


async def test_a_steam_that_cannot_be_reached_yields_nothing(session: AsyncMock):
    session.request.side_effect = TimeoutError()

    assert await SteamOpenIDService().verify(_assertion(), return_to=RETURN_TO) is None
