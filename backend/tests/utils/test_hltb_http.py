from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
from curl_cffi.requests import Headers
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
from curl_cffi.requests.exceptions import Timeout as CurlTimeout

from utils.hltb_http import (
    BrowserTLSAsyncTransport,
    BrowserTLSTransport,
    create_hltb_async_client,
    create_hltb_client,
    is_challenge_page,
    is_hltb_url,
)


def _curl_response(
    status_code: int = 200,
    headers: list[tuple[str, str]] | None = None,
    content: bytes = b'{"token": "t"}',
) -> SimpleNamespace:
    return SimpleNamespace(
        status_code=status_code,
        headers=Headers(headers or [("content-type", "application/json")]),
        content=content,
    )


@pytest.fixture
def curl_request() -> AsyncMock:
    return AsyncMock(return_value=_curl_response())


@pytest.fixture
async def client(curl_request: AsyncMock) -> AsyncIterator[httpx2.AsyncClient]:
    client = create_hltb_async_client()
    transport = client._transport
    assert isinstance(transport, BrowserTLSAsyncTransport)
    transport._session.request = curl_request  # type: ignore[method-assign]
    yield client
    await client.aclose()


async def test_sends_hltb_requests_through_curl(
    client: httpx2.AsyncClient, curl_request: AsyncMock
):
    response = await client.post(
        "https://howlongtobeat.com/api/search",
        json={"q": 1},
        headers={"Referer": "https://howlongtobeat.com", "x-auth-token": "t"},
    )

    assert response.json() == {"token": "t"}
    kwargs = curl_request.await_args_list[-1].kwargs
    assert kwargs["method"] == "POST"
    assert kwargs["url"] == "https://howlongtobeat.com/api/search"
    assert kwargs["data"] == b'{"q":1}'
    assert kwargs["allow_redirects"] is False
    assert kwargs["discard_cookies"] is True


@pytest.mark.parametrize(
    ("budget", "expected"),
    [
        (httpx2.Timeout(5.0), (5.0, 5.0)),
        (httpx2.Timeout(60.0, connect=10.0), (10.0, 60.0)),
        (httpx2.Timeout(None), 30),
    ],
    ids=["default", "split", "unbounded"],
)
async def test_keeps_the_connect_and_read_budgets(
    client: httpx2.AsyncClient,
    curl_request: AsyncMock,
    budget: httpx2.Timeout,
    expected: object,
):
    await client.get("https://howlongtobeat.com/", timeout=budget)

    assert curl_request.await_args_list[-1].kwargs["timeout"] == expected


async def test_leaves_the_browser_headers_to_curl(
    client: httpx2.AsyncClient, curl_request: AsyncMock
):
    await client.get(
        "https://howlongtobeat.com/",
        headers={"User-Agent": "python-httpx", "Referer": "https://howlongtobeat.com"},
    )

    headers = curl_request.await_args_list[-1].kwargs["headers"]
    sent = {key.lower() for key, _ in headers}
    assert sent == {"referer"}


async def test_drops_the_encoding_curl_already_decoded(
    client: httpx2.AsyncClient, curl_request: AsyncMock
):
    curl_request.return_value = _curl_response(
        headers=[
            ("content-type", "text/html"),
            ("content-encoding", "br"),
            ("content-length", "3"),
        ],
        content=b"<p>decoded</p>",
    )

    response = await client.get("https://howlongtobeat.com/")

    assert response.text == "<p>decoded</p>"
    assert "content-encoding" not in response.headers


async def test_the_body_can_be_streamed_raw(client: httpx2.AsyncClient):
    async with client.stream(
        "GET", "https://howlongtobeat.com/games/1.png"
    ) as response:
        body = b"".join([chunk async for chunk in response.aiter_raw()])

    assert body == b'{"token": "t"}'


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/api/search",
        "http://howlongtobeat.com/api/search",
        "https://howlongtobeat.com.evil.test/api/search",
        "https://127.0.0.1/",
    ],
)
async def test_reaches_no_origin_but_hltb(
    client: httpx2.AsyncClient, curl_request: AsyncMock, url: str
):
    with pytest.raises(httpx2.UnsupportedProtocol):
        await client.get(url)

    curl_request.assert_not_awaited()


async def test_a_redirect_off_hltb_is_refused(
    client: httpx2.AsyncClient, curl_request: AsyncMock
):
    curl_request.return_value = _curl_response(
        status_code=302, headers=[("location", "http://169.254.169.254/")]
    )

    with pytest.raises(httpx2.UnsupportedProtocol):
        await client.get("https://howlongtobeat.com/game/1", follow_redirects=True)

    assert curl_request.await_count == 1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CurlTimeout("slow"), httpx2.TimeoutException),
        (CurlConnectionError("down"), httpx2.ConnectError),
    ],
)
async def test_curl_errors_surface_as_httpx_errors(
    client: httpx2.AsyncClient,
    curl_request: AsyncMock,
    error: Exception,
    expected: type[Exception],
):
    curl_request.side_effect = error

    with pytest.raises(expected):
        await client.get("https://howlongtobeat.com/")


def test_the_sync_client_goes_through_curl_too():
    client = create_hltb_client()
    transport = client._transport
    assert isinstance(transport, BrowserTLSTransport)
    curl_request = MagicMock(return_value=_curl_response())
    transport._session.request = curl_request  # type: ignore[method-assign]

    with client:
        assert client.get("https://howlongtobeat.com/").json() == {"token": "t"}
        with pytest.raises(httpx2.UnsupportedProtocol):
            client.get("https://example.com/")

    curl_request.assert_called_once()


@pytest.mark.parametrize(
    ("response", "challenged"),
    [
        (
            httpx2.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><title>Client Challenge</title></html>",
            ),
            True,
        ),
        (
            httpx2.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><title>HowLongToBeat</title></html>",
            ),
            False,
        ),
        (httpx2.Response(200, json={"title": "Client Challenge"}), False),
    ],
    ids=["challenge", "page", "json"],
)
def test_is_challenge_page(response: httpx2.Response, challenged: bool):
    assert is_challenge_page(response) is challenged


@pytest.mark.parametrize(
    ("url", "on_origin"),
    [
        ("https://howlongtobeat.com/games/1.png", True),
        ("https://HowLongToBeat.com:443/", True),
        ("https://user:pass@howlongtobeat.com/", False),
        ("https://howlongtobeat.com:8443/", False),
        ("http://howlongtobeat.com/", False),
        ("https://cdn.howlongtobeat.com/", False),
    ],
)
def test_is_hltb_url(url: str, on_origin: bool):
    assert is_hltb_url(url) is on_origin
