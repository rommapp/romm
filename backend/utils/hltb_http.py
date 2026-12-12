"""HowLongToBeat clients with a browser's TLS handshake, which HLTB's CDN requires."""

from typing import Final

import httpx2
from curl_cffi.requests import AsyncSession, Response, Session
from curl_cffi.requests.exceptions import RequestException, Timeout

from config import has_proxy_env
from utils.hltb_search import HLTB_BASE_URL

_IMPERSONATE: Final[str] = "chrome"

# httpcore's SSRF guard does not cover libcurl, so the transport only reaches this
# origin, and an endpoint read from GitHub cannot point it at another host.
_ALLOWED_ORIGIN: Final[httpx2.URL] = httpx2.URL(HLTB_BASE_URL)

# curl replaces these httpx defaults with the impersonated browser's. The session
# token is bound to that User-Agent, which the CDN checks against the handshake.
_REQUEST_HEADERS_DROPPED: Final[frozenset[str]] = frozenset(
    {"accept", "accept-encoding", "connection", "content-length", "host", "user-agent"}
)

# curl has already decoded and de-chunked the body it hands back.
_RESPONSE_HEADERS_DROPPED: Final[frozenset[str]] = frozenset(
    {"content-encoding", "content-length", "transfer-encoding"}
)

_CHALLENGE_TITLE: Final[str] = "<title>Client Challenge</title>"


def is_challenge_page(response: httpx2.Response) -> bool:
    """True when HLTB's CDN answered with its bot challenge instead of the resource."""
    content_type = response.headers.get("content-type", "")
    return content_type.startswith("text/html") and _CHALLENGE_TITLE in response.text


def is_hltb_url(url: str | httpx2.URL) -> bool:
    """True when `url` is on HowLongToBeat's origin, the only one its client reaches."""
    url = httpx2.URL(url)
    return not url.userinfo and (url.scheme, url.host, url.port) == (
        _ALLOWED_ORIGIN.scheme,
        _ALLOWED_ORIGIN.host,
        _ALLOWED_ORIGIN.port,
    )


def _check_origin(request: httpx2.Request) -> None:
    if not is_hltb_url(request.url):
        raise httpx2.UnsupportedProtocol(
            f"The HowLongToBeat client can only reach {HLTB_BASE_URL}", request=request
        )


def _timeout(request: httpx2.Request) -> float | tuple[float, float]:
    timeout = request.extensions.get("timeout", {})
    connect, read = timeout.get("connect"), timeout.get("read")
    # curl bounds the whole transfer, so a pair keeps httpx's connect and read budgets.
    if connect and read:
        return connect, read
    return read or connect or 30


def _request_kwargs(request: httpx2.Request) -> dict[str, object]:
    return {
        "method": request.method,
        "url": str(request.url),
        "headers": [
            (key, value)
            for key, value in request.headers.multi_items()
            if key.lower() not in _REQUEST_HEADERS_DROPPED
        ],
        "data": request.content or None,
        "timeout": _timeout(request),
        # httpx follows redirects itself, so every hop passes _check_origin.
        "allow_redirects": False,
        # httpx keeps the cookie jar and sends the cookies as a header.
        "discard_cookies": True,
    }


def _to_httpx(response: Response, request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        status_code=response.status_code,
        headers=[
            (key, value)
            for key, value in response.headers.multi_items()
            if value is not None and key.lower() not in _RESPONSE_HEADERS_DROPPED
        ],
        # A stream, not content=, which httpx marks as already read, so
        # callers can still iterate the body with aiter_raw().
        stream=httpx2.ByteStream(response.content),
        request=request,
    )


def _to_httpx_error(exc: RequestException, request: httpx2.Request) -> httpx2.HTTPError:
    if isinstance(exc, Timeout):
        return httpx2.TimeoutException(str(exc), request=request)
    return httpx2.ConnectError(str(exc), request=request)


class BrowserTLSAsyncTransport(httpx2.AsyncBaseTransport):
    def __init__(self) -> None:
        self._session = AsyncSession(
            impersonate=_IMPERSONATE, trust_env=has_proxy_env()
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        _check_origin(request)
        await request.aread()
        try:
            response = await self._session.request(**_request_kwargs(request))  # type: ignore[arg-type]
        except RequestException as exc:
            raise _to_httpx_error(exc, request) from exc
        return _to_httpx(response, request)

    async def aclose(self) -> None:
        await self._session.close()


class BrowserTLSTransport(httpx2.BaseTransport):
    def __init__(self) -> None:
        self._session = Session(impersonate=_IMPERSONATE, trust_env=has_proxy_env())

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        _check_origin(request)
        request.read()
        try:
            response = self._session.request(**_request_kwargs(request))  # type: ignore[arg-type]
        except RequestException as exc:
            raise _to_httpx_error(exc, request) from exc
        return _to_httpx(response, request)

    def close(self) -> None:
        self._session.close()


def hltb_mounts() -> dict[str, httpx2.AsyncBaseTransport]:
    """Route HLTB's origin through the browser handshake on a shared client."""
    return {HLTB_BASE_URL: BrowserTLSAsyncTransport()}


def create_hltb_client() -> httpx2.Client:
    return httpx2.Client(transport=BrowserTLSTransport())
