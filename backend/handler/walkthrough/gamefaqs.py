"""Fetch GameFAQs text guides into the walkthrough document model.

Design note: we extract plain text only and never store or serve remote HTML.
GameFAQs text guides live inside a `<pre>` (or a `#faqtext` container), so
pulling the text out sidesteps HTML sanitization entirely: nothing script
capable is ever persisted. The outbound request also rides the shared,
SSRF-protected httpx client, with an extra host allowlist below.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Final, TypedDict
from urllib.parse import urlparse

import httpx2

from logger.logger import log
from utils.context import ctx_httpx_client

GAMEFAQS_CANONICAL_HOST: Final = "gamefaqs.gamespot.com"
GAMEFAQS_HOSTS = frozenset(
    {
        GAMEFAQS_CANONICAL_HOST,
        "www.gamefaqs.com",
        "gamefaqs.com",
    }
)

WAYBACK_CDX_URL: Final = "https://web.archive.org/cdx/search/cdx"
WAYBACK_WEB_URL: Final = "https://web.archive.org/web"
_WAYBACK_TIMESTAMP_RE: Final = re.compile(r"[0-9]{14}")
# Bounds both archive requests together, since the web client gives up after 120s.
ARCHIVE_TIMEOUT_SECONDS: Final = 60.0

# Cap the response we will read into memory (guides are text; 8 MiB is plenty).
MAX_GUIDE_BYTES = 8 * 1024 * 1024

_TITLE_SUFFIXES = (" - Guide and Walkthrough", " - FAQ", " - GameFAQs")


class ParsedGuide(TypedDict):
    title: str | None
    author: str | None
    text: str


class FetchedGuide(ParsedGuide):
    source_url: str
    archived_at: datetime | None


class GameFAQsFetchError(Exception):
    """Raised when a GameFAQs guide cannot be fetched or parsed."""


class BotChallengeError(Exception):
    """Raised when a site answers with an anti-bot page."""


def validate_gamefaqs_url(url: str) -> str:
    """Return the URL if it is a well-formed https GameFAQs URL, else raise."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Walkthrough URL must use https")
    host = (parsed.hostname or "").lower()
    if host not in GAMEFAQS_HOSTS:
        raise ValueError(
            "Only GameFAQs guide URLs are supported "
            f"(allowed hosts: {', '.join(sorted(GAMEFAQS_HOSTS))})"
        )
    # The path is appended to the archive's URL, where ".." would leave the guide.
    if {".", ".."} & set(parsed.path.split("/")):
        raise ValueError("Walkthrough URL must not contain relative path segments")
    return url


class _GuideExtractor(HTMLParser):
    """Pull the guide title, author, and body text out of a GameFAQs page.

    Body text is captured from any `<pre>` element or any element whose id or
    class contains "faqtext". Meta tags supply the title/author when present.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.author: str | None = None
        self._meta_title: str | None = None
        self._capture_depth = 0
        self._in_title = False
        self._title_buf: list[str] = []
        self._body_buf: list[str] = []

    @staticmethod
    def _is_capture_tag(tag: str, attrs: dict[str, str]) -> bool:
        if tag == "pre":
            return True
        ident = f"{attrs.get('id', '')} {attrs.get('class', '')}".lower()
        return "faqtext" in ident

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}

        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if content and name == "author" and not self.author:
                self.author = content[:512]
            if content and prop == "og:title" and not self._meta_title:
                self._meta_title = content

        if self._capture_depth > 0:
            self._capture_depth += 1
        elif self._is_capture_tag(tag, attr_map):
            self._capture_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if self._capture_depth > 0:
            self._capture_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        if self._capture_depth > 0:
            self._body_buf.append(data)

    def finalize(self) -> ParsedGuide:
        raw_title = self._meta_title or "".join(self._title_buf).strip() or None
        title = _clean_title(raw_title)
        text = "".join(self._body_buf).strip()
        return ParsedGuide(title=title, author=self.author, text=text)


def _clean_title(title: str | None) -> str | None:
    if not title:
        return None
    cleaned = title.strip()
    for suffix in _TITLE_SUFFIXES:
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    return cleaned[:512] or None


def parse_gamefaqs_guide(html: str) -> ParsedGuide:
    """Parse a GameFAQs guide HTML string into title/author/text.

    Pure function (no I/O) so it can be unit-tested against saved fixtures.
    """
    extractor = _GuideExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor.finalize()


def is_bot_challenge(response: httpx2.Response) -> bool:
    """Whether the response is an anti-bot interstitial rather than the guide.

    Cloudflare marks a served challenge with `Cf-Mitigated`; some edges only
    identify themselves in `Server` alongside the refusal status.
    """
    if response.status_code not in (403, 503):
        return False
    if "cf-mitigated" in response.headers:
        return True
    return "cloudflare" in response.headers.get("server", "").lower()


async def _get_page(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    follow_redirects: bool = False,
) -> str:
    """GET a page's text, reading at most MAX_GUIDE_BYTES of it.

    Raises:
        BotChallengeError: The site served an anti-bot page.
        httpx2.HTTPError: The request failed or returned an error status.
    """
    client = ctx_httpx_client.get()
    request = client.build_request(
        "GET", url, headers=headers, params=params, timeout=30.0
    )
    # Streamed so the cap bounds what is read, not a body already buffered in full.
    response = await client.send(
        request, stream=True, follow_redirects=follow_redirects
    )
    try:
        if is_bot_challenge(response):
            raise BotChallengeError
        response.raise_for_status()

        chunks: list[bytes] = []
        read = 0
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            read += len(chunk)
            if read >= MAX_GUIDE_BYTES:
                break
    finally:
        await response.aclose()
    # Old snapshots can predate UTF-8, so the declared charset wins.
    return b"".join(chunks)[:MAX_GUIDE_BYTES].decode(
        response.encoding or "utf-8", errors="replace"
    )


async def _latest_snapshot_timestamp(page_url: str) -> str | None:
    """The Wayback Machine timestamp of a page's newest good capture, if any."""
    body = await _get_page(
        WAYBACK_CDX_URL,
        params={
            "url": page_url,
            "matchType": "exact",
            "filter": "statuscode:200",
            "fl": "timestamp",
            "limit": "-1",
        },
    )
    timestamp = body.strip()
    return timestamp if _WAYBACK_TIMESTAMP_RE.fullmatch(timestamp) else None


async def _fetch_archived_guide(url: str) -> FetchedGuide | None:
    """Fetch a guide's newest Wayback Machine snapshot, or None without a usable one."""
    # Snapshots are filed under the canonical host, without tracking parameters.
    page_url = f"https://{GAMEFAQS_CANONICAL_HOST}{urlparse(url).path.rstrip('/')}"
    try:
        async with asyncio.timeout(ARCHIVE_TIMEOUT_SECONDS):
            timestamp = await _latest_snapshot_timestamp(page_url)
            if timestamp is None:
                return None
            archived_at = datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(
                tzinfo=timezone.utc
            )
            # "id_" asks for the page as captured, without the archive's toolbar.
            content = await _get_page(f"{WAYBACK_WEB_URL}/{timestamp}id_/{page_url}")
    except (
        httpx2.HTTPError,
        httpx2.InvalidURL,
        BotChallengeError,
        TimeoutError,
        ValueError,
    ) as exc:
        log.warning(f"Could not fetch an archived copy of {page_url}: {exc!r}")
        return None

    guide = parse_gamefaqs_guide(content)
    if not guide["text"]:
        return None
    return FetchedGuide(
        **guide,
        source_url=f"{WAYBACK_WEB_URL}/{timestamp}/{page_url}",
        archived_at=archived_at,
    )


async def fetch_gamefaqs_guide(url: str) -> FetchedGuide:
    """Fetch and parse a GameFAQs guide, from the Wayback Machine if it is blocked.

    Raises:
        GameFAQsFetchError: No guide text could be fetched.
    """
    validate_gamefaqs_url(url)

    try:
        content = await _get_page(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; RomM/1.0; +https://romm.app)",
                "Accept": "text/html,application/xhtml+xml",
            },
            follow_redirects=True,
        )
    except BotChallengeError as exc:
        archived = await _fetch_archived_guide(url)
        if archived is not None:
            return archived
        raise GameFAQsFetchError(
            "GameFAQs is blocking automated requests for this guide, and no "
            "archived copy could be used. Open the guide in your browser, save "
            "it as a text file, and upload it here instead."
        ) from exc
    except Exception as exc:
        raise GameFAQsFetchError(f"Could not fetch guide: {exc}") from exc

    guide = parse_gamefaqs_guide(content)
    if not guide["text"]:
        raise GameFAQsFetchError(
            "No guide text found at that URL. It may be a formatted guide or "
            "an unsupported page."
        )
    return FetchedGuide(**guide, source_url=url, archived_at=None)
