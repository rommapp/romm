from pathlib import Path
from typing import cast

import pytest

from handler import html5
from handler.redis_handler import sync_cache

TAG = html5.BRIDGE_TAG


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (
            b"<!DOCTYPE html><html><head><script>1</script></head>",
            b"<!DOCTYPE html><html><head>" + TAG + b"<script>1</script></head>",
        ),
        (
            b'<!-- hi --><!doctype html>\n<HTML lang="en">\n<HEAD id="h"><title>',
            b'<!-- hi --><!doctype html>\n<HTML lang="en">\n<HEAD id="h">'
            + TAG
            + b"<title>",
        ),
        (
            b"<!doctype html><script>1</script>",
            b"<!doctype html>" + TAG + b"<script>1</script>",
        ),
        (b"<canvas></canvas>", TAG + b"<canvas></canvas>"),
        # A <head> inside a script is text, and too late in any case.
        (
            b"<script>'<head>'</script>",
            TAG + b"<script>'<head>'</script>",
        ),
        (b"<header>", TAG + b"<header>"),
        (b"\xef\xbb\xbf<html><body>", b"\xef\xbb\xbf<html>" + TAG + b"<body>"),
        (b"", TAG),
        (
            b'<?xml version="1.0"?>\n<!DOCTYPE html><html><head>',
            b'<?xml version="1.0"?>\n<!DOCTYPE html><html><head>' + TAG,
        ),
    ],
)
def test_the_bridge_precedes_every_script(page: bytes, expected: bytes):
    assert html5.inject_bridge(page) == expected


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_a_utf16_page_keeps_its_encoding(codec: str):
    page = "\ufeff<!doctype html><head><title>é</title>".encode(codec)

    assert html5.inject_bridge(page).decode(codec) == (
        f"\ufeff<!doctype html><head>{TAG.decode()}<title>é</title>"
    )


def test_a_large_page_is_streamed_whole(tmp_path: Path):
    body = b"<head>" + b"x" * (html5._CHUNK_SIZE * 2 + 5)
    page = tmp_path / "index.html"
    page.write_bytes(body)

    assert b"".join(html5.stream_page(page)) == html5.inject_bridge(body)


@pytest.mark.parametrize(
    ("paths", "entry"),
    [
        (["about.html", "Index.HTML", "js/index.html"], "Index.HTML"),
        (["index.htm", "index.html"], "index.html"),
        (["b.html", "a.html"], "a.html"),
        (["docs/index.html", "game.js"], None),
    ],
)
def test_finds_the_page_that_starts_the_game(paths: list[str], entry: str | None):
    assert html5.find_entry(paths) == entry


def test_a_token_names_its_launch():
    launch = html5.Html5Launch(
        user_id=3, rom_id=9, folder="browser/roms/HexGL", credential="abc"
    )

    assert html5.resolve_token(html5.create_token(launch)) == launch
    assert html5.resolve_token("unknown") is None


def test_reading_a_token_does_not_extend_it():
    token = html5.create_token(html5.Html5Launch(3, 9, "browser/roms/HexGL", "abc"))
    key = f"html5-launch:{token}"
    sync_cache.expire(key, 60)

    html5.resolve_token(token)

    assert 0 < cast(int, sync_cache.ttl(key)) <= 60


def test_the_sandbox_keeps_the_game_off_this_origin():
    assert "allow-same-origin" not in html5.CONTENT_SECURITY_POLICY
    assert "allow-top-navigation" not in html5.CONTENT_SECURITY_POLICY


def test_the_policy_lets_a_game_frame_its_own_pages():
    assert "frame-ancestors" not in html5.CONTENT_SECURITY_POLICY
