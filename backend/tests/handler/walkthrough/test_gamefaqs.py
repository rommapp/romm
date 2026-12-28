import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timezone

import httpx2
import pytest

from handler.walkthrough import (
    fetch_gamefaqs_guide,
    gamefaqs,
    parse_gamefaqs_guide,
    validate_gamefaqs_url,
)
from handler.walkthrough.gamefaqs import (
    MAX_GUIDE_BYTES,
    GameFAQsFetchError,
    is_bot_challenge,
)
from utils.context import ctx_httpx_client, set_context_var


def test_parse_extracts_title_author_and_pre_text():
    html = (
        "<html><head>"
        "<title>Chrono Trigger - FAQ/Walkthrough - GameFAQs</title>"
        '<meta name="author" content="John Doe">'
        '<meta property="og:title" content="Chrono Trigger FAQ">'
        "</head><body>"
        '<div id="faqtext"><pre>Line 1\nLine 2 &amp; more</pre></div>'
        "</body></html>"
    )
    guide = parse_gamefaqs_guide(html)
    assert guide["title"] == "Chrono Trigger FAQ"
    assert guide["author"] == "John Doe"
    assert guide["text"] == "Line 1\nLine 2 & more"


def test_parse_falls_back_to_title_tag_and_strips_suffix():
    html = (
        "<html><head><title>Some Guide - GameFAQs</title></head>"
        "<body><pre>body</pre></body></html>"
    )
    guide = parse_gamefaqs_guide(html)
    assert guide["title"] == "Some Guide"
    assert guide["text"] == "body"


def test_parse_no_guide_text_returns_empty():
    guide = parse_gamefaqs_guide("<html><body><p>nothing here</p></body></html>")
    assert guide["text"] == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://gamefaqs.gamespot.com/x",  # not https
        "https://evil.example.com/x",  # wrong host
        "ftp://gamefaqs.com/x",  # wrong scheme
        "https://notgamefaqs.com/x",  # lookalike host
        "https://gamefaqs.com:port/x",
        "https://gamefaqs.com/x\ty",
        "https://gamefaqs.com/../../web/2020id_/https://evil.example.com/x",
    ],
)
def test_validate_rejects_bad_urls(url):
    with pytest.raises(ValueError):
        validate_gamefaqs_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://gamefaqs.gamespot.com/snes/563538-chrono-trigger/faqs/1",
        "https://www.gamefaqs.com/snes/563538/faqs/1",
        "https://gamefaqs.com/snes/563538/faqs/1",
    ],
)
def test_validate_accepts_gamefaqs_urls(url):
    assert validate_gamefaqs_url(url) == url


def test_detects_cloudflare_managed_challenge():
    # Headers as served by GameFAQs behind Cloudflare bot protection.
    response = httpx2.Response(
        403, headers={"cf-mitigated": "challenge", "server": "cloudflare"}
    )
    assert is_bot_challenge(response)


@pytest.mark.parametrize("status", [403, 503])
def test_detects_cloudflare_refusal_without_mitigation_header(status):
    assert is_bot_challenge(httpx2.Response(status, headers={"server": "cloudflare"}))


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (200, {"cf-mitigated": "challenge", "server": "cloudflare"}),  # served
        (403, {"server": "nginx"}),  # a real permission denial
        (404, {"server": "cloudflare"}),  # guide is gone, not blocked
        (500, {}),  # upstream fault
    ],
)
def test_other_responses_are_not_treated_as_challenges(status, headers):
    assert not is_bot_challenge(httpx2.Response(status, headers=headers))


GUIDE_URL = "https://gamefaqs.gamespot.com/snes/563538-chrono-trigger/faqs/1"
GUIDE_HTML = b"<title>Chrono Trigger - GameFAQs</title><pre>Guide body</pre>"
CDX_PATH = "/cdx/search/cdx"
TIMESTAMP = "20260405142435"

Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]
Serve = Callable[[Handler], list[httpx2.Request]]


@pytest.fixture
async def serve() -> AsyncGenerator[Serve]:
    """Answer the shared client's requests from a handler, and record them."""
    requests: list[httpx2.Request] = []
    handlers: list[Handler] = []

    async def dispatch(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        response = handlers[-1](request)
        return response if isinstance(response, httpx2.Response) else await response

    def install(handler: Handler) -> list[httpx2.Request]:
        handlers.append(handler)
        return requests

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(dispatch)) as client:
        async with set_context_var(ctx_httpx_client, client):
            yield install


def _blocked_with_archive(
    cdx: httpx2.Response, snapshot: httpx2.Response | None = None
) -> Handler:
    """Serve a challenge for GameFAQs and the given responses for the Wayback Machine."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host != "web.archive.org":
            return httpx2.Response(403, headers={"cf-mitigated": "challenge"})
        if request.url.path == CDX_PATH:
            return cdx
        assert snapshot is not None, "no snapshot should be requested"
        return snapshot

    return handler


async def test_fetch_stops_reading_at_the_size_cap(serve: Serve):
    """The cap must bound what is read, not truncate an already-buffered body."""
    oversized = b"<pre>" + b"x" * (MAX_GUIDE_BYTES * 2)
    serve(lambda _: httpx2.Response(200, content=oversized))

    guide = await fetch_gamefaqs_guide(GUIDE_URL)

    # Body is capped, and the guide still parses out of the truncated HTML.
    assert 0 < len(guide["text"]) <= MAX_GUIDE_BYTES


async def test_fetch_leaves_the_archive_alone_when_gamefaqs_answers(serve: Serve):
    requests = serve(lambda _: httpx2.Response(200, content=GUIDE_HTML))

    guide = await fetch_gamefaqs_guide(GUIDE_URL)

    assert guide["text"] == "Guide body"
    assert guide["source_url"] == GUIDE_URL
    assert guide["archived_at"] is None
    assert [r.url.host for r in requests] == ["gamefaqs.gamespot.com"]


@pytest.mark.parametrize(
    "url",
    [
        GUIDE_URL,
        f"{GUIDE_URL}/?utm_source=newsletter#top",
        "https://www.gamefaqs.com/snes/563538-chrono-trigger/faqs/1",
    ],
)
async def test_blocked_fetch_uses_the_latest_snapshot(serve: Serve, url: str):
    requests = serve(
        _blocked_with_archive(
            httpx2.Response(200, text=f"{TIMESTAMP}\n"),
            httpx2.Response(200, content=GUIDE_HTML),
        )
    )

    guide = await fetch_gamefaqs_guide(url)

    assert guide["title"] == "Chrono Trigger"
    assert guide["text"] == "Guide body"
    assert guide["archived_at"] == datetime(2026, 4, 5, 14, 24, 35, tzinfo=timezone.utc)
    assert guide["source_url"] == f"https://web.archive.org/web/{TIMESTAMP}/{GUIDE_URL}"
    _, lookup, snapshot = requests
    assert lookup.url.params["url"] == GUIDE_URL
    assert (
        str(snapshot.url) == f"https://web.archive.org/web/{TIMESTAMP}id_/{GUIDE_URL}"
    )


async def test_snapshot_is_decoded_with_its_declared_charset(serve: Serve):
    serve(
        _blocked_with_archive(
            httpx2.Response(200, text=TIMESTAMP),
            httpx2.Response(
                200,
                headers={"content-type": "text/html; charset=ISO-8859-1"},
                content="<pre>Pokémon</pre>".encode("iso-8859-1"),
            ),
        )
    )

    guide = await fetch_gamefaqs_guide(GUIDE_URL)

    assert guide["text"] == "Pokémon"


@pytest.mark.parametrize(
    ("cdx", "snapshot"),
    [
        pytest.param(httpx2.Response(200, text=""), None, id="never-archived"),
        pytest.param(httpx2.Response(503), None, id="archive-down"),
        pytest.param(httpx2.Response(200, text="<html>"), None, id="bad-index"),
        pytest.param(
            httpx2.Response(200, text="99999999999999"), None, id="impossible-date"
        ),
        pytest.param(
            httpx2.Response(200, text=TIMESTAMP),
            httpx2.Response(200, text="<p>an image map</p>"),
            id="no-guide-text",
        ),
        pytest.param(
            httpx2.Response(200, text=TIMESTAMP),
            httpx2.Response(302, headers={"location": "https://example.com/"}),
            id="redirect",
        ),
    ],
)
async def test_blocked_fetch_without_a_usable_snapshot_explains_how_to_recover(
    serve: Serve, cdx: httpx2.Response, snapshot: httpx2.Response | None
):
    """A challenge must surface as actionable advice, not an opaque 403."""
    serve(_blocked_with_archive(cdx, snapshot))

    with pytest.raises(GameFAQsFetchError) as exc:
        await fetch_gamefaqs_guide(GUIDE_URL)

    assert "blocking automated requests" in str(exc.value)
    assert "upload" in str(exc.value)


async def test_blocked_fetch_gives_up_on_a_slow_archive(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(gamefaqs, "ARCHIVE_TIMEOUT_SECONDS", 0.01)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "web.archive.org":
            await asyncio.sleep(5)
        return httpx2.Response(403, headers={"cf-mitigated": "challenge"})

    requests = serve(handler)

    with pytest.raises(GameFAQsFetchError, match="blocking automated requests"):
        await fetch_gamefaqs_guide(GUIDE_URL)

    assert len(requests) == 2


async def test_blocked_fetch_of_an_overlong_url_explains_how_to_recover(serve: Serve):
    """The archive lookup's URL is longer than the guide's, so only it is refused."""
    serve(_blocked_with_archive(httpx2.Response(200, text="")))

    with pytest.raises(GameFAQsFetchError, match="blocking automated requests"):
        await fetch_gamefaqs_guide(GUIDE_URL + "1" * 65_430)


async def test_missing_guide_does_not_use_the_archive(serve: Serve):
    requests = serve(lambda _: httpx2.Response(404))

    with pytest.raises(GameFAQsFetchError, match="Could not fetch guide"):
        await fetch_gamefaqs_guide(GUIDE_URL)

    assert len(requests) == 1
