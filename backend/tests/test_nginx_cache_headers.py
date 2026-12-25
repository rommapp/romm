"""Guards the asset caching policy in the nginx template (issue #3890).

The Docker image's nginx serves the whole frontend. Assets fall into caching
classes and the template must sort each request into the right one:

  * Frozen forever (fingerprinted): content-hashed Vite bundles
    (``index-<hash>.js``) and library resources requested with a cache-busting
    query (covers ``?ts=``, manuals ``?v=``). The URL changes when the file
    does, so a cached copy is never stale.
  * Revalidating (stable URLs across image upgrades / re-scrapes): the bundled
    EmulatorJS/Ruffle runtimes, icons/fonts/logos, and the query-less resources
    (screenshots, RA badges, which reuse names like ``0.jpg`` and are
    overwritten in place).
  * ``no-cache`` (must always be fresh): ``index.html``, the service worker,
    and the root favicons/manifest.

The resources bucket splits on whether a recognized version param (``ts``/``v``)
is present, via the ``$resources_cache_control`` map (an unrelated query like
``?download=1`` must not freeze a stable file). Rather than grepping the
template for a string, this parses the ``location`` and ``map`` blocks and
replays nginx's matching for representative URLs, asserting the
``Cache-Control`` each resolves to.
"""

import re
from functools import partial
from pathlib import Path

import pytest

NGINX_TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "docker"
    / "nginx"
    / "templates"
    / "default.conf.template"
)

IMMUTABLE_MAX_AGE = 31536000  # one year, in seconds
# Any revalidating cache must stay well under this so upgrades/re-scrapes show.
MAX_REVALIDATING_AGE = 86400  # one day, in seconds


def _read_block(text: str, start: int) -> tuple[str, int]:
    """Return (body, end) for a brace block whose opening ``{`` is at start-1,
    scanning to the matching ``}``. Blocks in this template do not nest."""
    depth = 1
    i = start
    while i < len(text) and depth:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
        i += 1
    return text[start : i - 1], i


# Each map's output variable -> (source expression, {key: value}).
NginxMaps = dict[str, tuple[str, dict[str, str]]]
NginxConfig = tuple[list["Location"], NginxMaps]


class Location:
    """A parsed nginx ``location``: modifier, match, and the Cache-Control it
    sets (a quoted literal, or a ``$variable`` resolved through a map)."""

    def __init__(self, modifier: str, match: str, body: str):
        self.modifier = modifier
        self.match = match
        self.body = body
        cache = re.search(
            r'add_header\s+Cache-Control\s+(?:"([^"]*)"|(\$[A-Za-z0-9_]+))',
            body,
            re.IGNORECASE,
        )
        self.cache_control = (
            (cache.group(1) if cache.group(1) is not None else cache.group(2))
            if cache
            else None
        )

    @property
    def is_regex(self) -> bool:
        return self.modifier in ("~", "~*")

    @property
    def is_prefix(self) -> bool:
        return self.modifier in ("", "^~")


def _parse_locations(text: str) -> list[Location]:
    """Extract every ``location`` block, preserving file order (nginx evaluates
    regex locations in the order they appear)."""
    locations: list[Location] = []
    header = re.compile(r'location\s+(=|\^~|~\*|~)?\s*(?:"([^"]+)"|(\S+))\s*\{')
    for m in header.finditer(text):
        modifier = m.group(1) or ""
        match = m.group(2) if m.group(2) is not None else m.group(3)
        body, _ = _read_block(text, m.end())
        locations.append(Location(modifier, match, body))
    return locations


def _parse_maps(text: str) -> NginxMaps:
    """Parse ``map <source> $out { key value; ... }`` -> {out: (source, {key: value})}."""
    maps: NginxMaps = {}
    entry = re.compile(r'(?:"([^"]*)"|(\S+))\s+(?:"([^"]*)"|(\S+))\s*;')
    for m in re.finditer(
        r'map\s+(?:"([^"]+)"|(\$[A-Za-z0-9_]+))\s+\$([A-Za-z0-9_]+)\s*\{', text
    ):
        input_var = m.group(1) if m.group(1) is not None else m.group(2)
        output_var = m.group(3)
        body, _ = _read_block(text, m.end())
        entries: dict[str, str] = {}
        for e in entry.finditer(body):
            key = e.group(1) if e.group(1) is not None else e.group(2)
            value = e.group(3) if e.group(3) is not None else e.group(4)
            entries[key] = value
        maps[output_var] = (input_var, entries)
    return maps


def _expand_vars(
    expr: str,
    url: str,
    maps: NginxMaps,
    accept: str = "",
    captures: dict[str, str | None] | None = None,
) -> str:
    """Resolve nginx variables referenced inside a map's input or output expression."""
    path, _, query = url.partition("?")
    builtins = {
        "args": query,
        "is_args": "?" if query else "",
        "uri": path,
        "request_uri": url,
        "http_accept": accept,
    }

    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if captures and captures.get(name) is not None:
            return captures[name] or ""
        if name in builtins:
            return builtins[name]
        if name in maps:
            sub_in, sub_entries = maps[name]
            return _eval_map(sub_in, sub_entries, url, maps, accept) or ""
        raise NotImplementedError(f"nginx variable ${name} not modelled")

    return re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", repl, expr)


def _eval_map(
    input_var: str,
    entries: dict[str, str],
    url: str,
    maps: NginxMaps,
    accept: str = "",
) -> str | None:
    """Resolve an nginx ``map`` for ``url``, mirroring nginx precedence: exact
    keys first, then regex keys (``~``/``~*``) in order, else ``default``."""
    value = _expand_vars(input_var, url, maps, accept)

    for key, out in entries.items():
        if key != "default" and not key.startswith("~") and key == value:
            return _expand_vars(out, url, maps, accept)
    for key, out in entries.items():
        if key.startswith("~"):
            pattern = key[1:]
            flags = re.IGNORECASE if pattern.startswith("*") else 0
            # Translate PCRE named captures (?<name>...) to Python (?P<name>...).
            py_pattern = re.sub(
                r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pattern.lstrip("*")
            )
            if m := re.search(py_pattern, value, flags):
                return _expand_vars(out, url, maps, accept, m.groupdict())
    default = entries.get("default")
    return _expand_vars(default, url, maps, accept) if default is not None else None


def _resolve(locations: list[Location], path: str) -> Location | None:
    """Replay nginx's location selection for ``path`` (query stripped): exact,
    then longest prefix, then first matching regex, else that prefix."""
    for loc in locations:
        if loc.modifier == "=" and loc.match == path:
            return loc

    best_prefix: Location | None = None
    for loc in locations:
        if loc.is_prefix and path.startswith(loc.match):
            if best_prefix is None or len(loc.match) > len(best_prefix.match):
                best_prefix = loc

    if best_prefix is not None and best_prefix.modifier == "^~":
        return best_prefix

    for loc in locations:
        if loc.is_regex:
            flags = re.IGNORECASE if loc.modifier == "~*" else 0
            if re.search(loc.match, path, flags):
                return loc

    return best_prefix


@pytest.fixture(scope="module")
def config() -> NginxConfig:
    text = NGINX_TEMPLATE.read_text()
    return _parse_locations(text), _parse_maps(text)


def _cache_control_for(config: NginxConfig, url: str) -> str | None:
    locations, maps = config
    loc = _resolve(locations, url.split("?", 1)[0])
    assert loc is not None, f"no location matched {url}"
    cc = loc.cache_control
    if cc is not None and cc.startswith("$"):
        input_var, entries = maps[cc[1:]]
        cc = _eval_map(input_var, entries, url, maps)
    return cc


# Fingerprinted -> safe to cache immutably forever. Library resources qualify
# only when they carry a cache-busting query (covers ?ts=, manuals ?v=).
IMMUTABLE_URLS = [
    "/assets/index-C-Cea5tF.js",
    "/assets/index-C-Cea5tF.css",
    "/assets/EmulatorJS--ZSfrbCp.js",  # hashed vite chunk with hyphens in name
    "/assets/emulatorjs-logotype-COnXko2R.svg",
    "/assets/inter-latin-Ckm5tF12.woff2",
    "/assets/romm/resources/roms/1/1/cover/small.png?ts=2026-01-01T00:00:00",
    "/assets/romm/resources/roms/1/1/cover/big.png?ts=1700000000",
    "/assets/romm/resources/roms/1/1/manual/1.pdf?v=1700000000",
]

# Stable URLs that must revalidate so an upgrade / re-scrape is picked up. This
# includes query-less resources: screenshots and RA badges reuse fixed names
# and are overwritten in place, so they are NOT safe to freeze.
REVALIDATING_URLS = [
    "/assets/emulatorjs/data/loader.js",  # bundled EmulatorJS runtime
    "/assets/emulatorjs/data/cores/snes9x-wasm.data",
    "/assets/ruffle/ruffle.js",
    "/assets/scrappers/ss.png",
    "/assets/platforms/default.ico",
    "/assets/isotipo.png",  # non-hashed file directly under /assets
    "/assets/patcherjs/patcherjs.png",
    "/assets/romm/resources/roms/1/1/screenshots/0.jpg",  # overwritten on re-scrape
    "/assets/romm/resources/roms/1/1/screenshots/1.jpg",
    "/assets/romm/resources/roms/1/1/ra/badges/12345.png",  # RA badge, no query
    # An unrelated query must NOT be mistaken for a version bust and frozen.
    "/assets/romm/resources/roms/1/1/screenshots/0.jpg?download=1",
]

# Served from ``location /`` (not /assets): index.html, the service worker and
# the favicons/manifest all keep stable names, so they must revalidate rather
# than be frozen. A stale index.html could point at purged, hashed bundles.
ROOT_REVALIDATING_URLS = [
    "/",
    "/index.html",
    "/library",  # SPA route -> index.html
    "/favicon.ico",
    "/favicon.svg",
    "/manifest.webmanifest",
    "/sw.js",
    "/apple-touch-icon.png",
]


@pytest.mark.parametrize("url", IMMUTABLE_URLS)
def test_fingerprinted_assets_are_immutable(config, url):
    cc = _cache_control_for(config, url)
    assert cc is not None, f"{url} has no Cache-Control"
    assert "immutable" in cc, f"{url} should be immutable, got: {cc!r}"
    max_age = re.search(r"max-age=(\d+)", cc)
    assert (
        max_age and int(max_age.group(1)) == IMMUTABLE_MAX_AGE
    ), f"{url} should cache for a year, got: {cc!r}"


@pytest.mark.parametrize("url", REVALIDATING_URLS)
def test_non_fingerprinted_assets_revalidate(config, url):
    cc = _cache_control_for(config, url)
    assert cc is not None, f"{url} should still be cacheable, got no Cache-Control"
    assert (
        "immutable" not in cc
    ), f"{url} keeps a stable URL across upgrades and must not be immutable: {cc!r}"
    assert (
        "must-revalidate" in cc
    ), f"{url} must revalidate so upgrades/re-scrapes propagate, got: {cc!r}"
    max_age = re.search(r"max-age=(\d+)", cc)
    assert (
        max_age and int(max_age.group(1)) <= MAX_REVALIDATING_AGE
    ), f"{url} cache window is too long to catch an upgrade: {cc!r}"


def test_resources_freeze_only_when_cache_busted(config):
    # Same resource tree: only a recognized version param (ts/v) freezes a
    # resource. A stable name with no query, or with an unrelated query, must
    # revalidate. This is why the resources bucket can't be a blanket immutable
    # rule, and why it keys on the param name rather than on "any query".
    cover = _cache_control_for(
        config, "/assets/romm/resources/roms/1/1/cover/small.png?ts=123"
    )
    screenshot = _cache_control_for(
        config, "/assets/romm/resources/roms/1/1/screenshots/0.jpg"
    )
    unrelated = _cache_control_for(
        config, "/assets/romm/resources/roms/1/1/screenshots/0.jpg?download=1"
    )
    assert cover is not None and screenshot is not None and unrelated is not None
    assert "immutable" in cover, f"cover should freeze, got: {cover!r}"
    assert (
        "immutable" not in screenshot and "must-revalidate" in screenshot
    ), f"queryless screenshot must revalidate, got: {screenshot!r}"
    assert (
        "immutable" not in unrelated and "must-revalidate" in unrelated
    ), f"unrelated ?download= must not freeze, got: {unrelated!r}"


@pytest.mark.parametrize("url", ROOT_REVALIDATING_URLS)
def test_root_files_revalidate(config, url):
    cc = _cache_control_for(config, url)
    assert cc is not None, f"{url} should carry a revalidating Cache-Control"
    assert "immutable" not in cc, f"{url} must not be immutable, got: {cc!r}"
    assert (
        "no-cache" in cc or "must-revalidate" in cc
    ), f"{url} must revalidate so deploys/updates propagate, got: {cc!r}"


@pytest.mark.parametrize(
    "url",
    [
        "/assets/romm/resources/metadata/launchbox.v1.sqlite",
        "/assets/romm/resources/metadata/.launchbox.v1.sqlite.abc.tmp",
        # A case-insensitive volume would serve the file under any casing.
        "/assets/romm/resources/Metadata/launchbox.v1.sqlite",
    ],
)
def test_metadata_dumps_are_never_served(config, url):
    locations, _ = config
    loc = _resolve(locations, url)
    assert loc is not None and re.search(r"\breturn\s+404\b", loc.body), url


@pytest.mark.parametrize(
    ("url", "expected_webp"),
    [
        (
            "/assets/romm/resources/roms/1/1/cover/big.png?ts=123",
            "/assets/romm/resources/roms/1/1/cover/big.webp",
        ),
        (
            "/assets/romm/resources/roms/1/1/screenshots/0.jpg",
            "/assets/romm/resources/roms/1/1/screenshots/0.webp",
        ),
        (
            "/assets/romm/resources/roms/1/1/box2d/box2d.PNG?ts=123",
            "/assets/romm/resources/roms/1/1/box2d/box2d.webp",
        ),
        (
            "/assets/romm/resources/collections/3/cover/small.jpeg?ts=1",
            "/assets/romm/resources/collections/3/cover/small.webp",
        ),
    ],
)
def test_resources_negotiate_webp_with_fallback_and_vary(
    config: NginxConfig, url: str, expected_webp: str
) -> None:
    locations, maps = config
    loc = _resolve(locations, url.split("?", 1)[0])
    assert loc is not None
    assert re.search(r"try_files\s+\$resources_webp_uri\s+\$uri\b", loc.body)
    assert re.search(r"add_header\s+Vary\s+\$resources_vary\s*;", loc.body)

    webp_in, webp_entries = maps["resources_webp_uri"]
    assert (
        _eval_map(webp_in, webp_entries, url, maps, accept="image/avif,image/webp,*/*")
        == expected_webp
    )
    assert (
        _eval_map(webp_in, webp_entries, url, maps, accept="image/png,*/*")
        == url.split("?", 1)[0]
    )
    assert (
        _eval_map(webp_in, webp_entries, url, maps, accept="image/webp;q=0, */*;q=0.8")
        == url.split("?", 1)[0]
    )

    vary_in, vary_entries = maps["resources_vary"]
    assert _eval_map(vary_in, vary_entries, url, maps) == "Accept"


@pytest.mark.parametrize(
    "url",
    [
        "/assets/romm/resources/roms/1/1/video/video.mp4?ts=1",
        "/assets/romm/resources/roms/1/1/manual/1.pdf?v=1",
        "/assets/romm/resources/roms/1/1/cover/big.webp?ts=1",
        "/assets/romm/resources/roms/1/1/logo/logo.avif",
        "/assets/romm/resources/roms/1/1/logo/vector.svg",
        "/assets/romm/resources/tmp/uploads/chunk.png",
    ],
)
def test_non_convertible_resources_skip_webp_negotiation(
    config: NginxConfig, url: str
) -> None:
    _, maps = config
    webp_in, webp_entries = maps["resources_webp_uri"]
    assert (
        _eval_map(webp_in, webp_entries, url, maps, accept="image/webp")
        == url.split("?", 1)[0]
    )

    vary_in, vary_entries = maps["resources_vary"]
    assert _eval_map(vary_in, vary_entries, url, maps) == ""


@pytest.mark.parametrize(
    "path",
    [
        "/assets/romm/resources/roms/1/1/cover/notes.txt",
        "/assets/romm/resources/roms/1/1/cover/big.png",
    ],
)
def test_accept_header_never_reaches_the_served_path(config, path: str):
    _, maps = config
    webp_in, webp_entries = maps["resources_webp_uri"]

    served = _eval_map(
        webp_in, webp_entries, path, maps, accept="image/webp|/etc/secret"
    )

    assert served in (path, path.replace(".png", ".webp"))


def _map_value(config: NginxConfig, output: str, value: str) -> str | None:
    """What a map yields for a value of its source variable."""
    _, maps = config
    _, entries = maps[output]
    return _eval_map(value, entries, "", maps)


@pytest.mark.parametrize("media_type", ["text/html", "image/svg+xml", "", "text/xml"])
def test_library_files_are_sandboxed_by_type(config, media_type: str):
    assert (_map_value(config, "library_csp", media_type) or "").startswith("sandbox;")
    assert _map_value(config, "library_csp", "application/pdf") == ""


def test_only_html5_game_files_are_readable_across_origins(config):
    value = partial(_map_value, config, "library_allow_origin")

    assert value("/api/roms/1/html5/token/js/game.js") == "*"
    assert value("/api/roms/1/content/game.zip") == ""
    assert value("/api/roms/1/content/x?next=/api/roms/1/html5/") == ""


def test_the_library_location_uses_those_maps(config):
    locations, _ = config
    library = next(loc for loc in locations if loc.match == "/library/")

    assert "Content-Security-Policy $library_csp" in library.body
    assert "Access-Control-Allow-Origin $library_allow_origin" in library.body


def test_html5_tokens_are_not_logged():
    text = (NGINX_TEMPLATE.parents[1] / "default.conf").read_text()
    config: NginxConfig = ([], _parse_maps(text))

    assert "$request_uri" not in text.partition("log_format")[2].partition(";")[0]
    assert (
        _map_value(config, "logged_uri", "/api/roms/1/html5/secret/js/a.js?v=1")
        == "/api/roms/1/html5/-/js/a.js?v=1"
    )
