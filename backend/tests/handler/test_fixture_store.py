import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from handler import fixture_store
from handler.fixture_store import (
    FIXTURE_SOURCES,
    KNOWN_BIOS_FILE,
    MAME_TABLE,
    PS1_SERIAL_TABLE,
    fixture_get,
)
from models.firmware import Firmware


@pytest.fixture
def isolated_fixture_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    """Build the fixture store from scratch in a folder of the test's own."""
    directory = tmp_path / "fixtures"
    monkeypatch.setattr(fixture_store, "FIXTURE_STORE_DIR", directory)
    fixture_store.fixture_store.cache_clear()
    yield directory
    fixture_store.fixture_store.cache_clear()


def test_every_index_is_read_from_the_shipped_json() -> None:
    for table, path in FIXTURE_SOURCES.items():
        with path.open() as f:
            key, value = next(iter(json.load(f).items()))
        assert fixture_get(table, key) == value, table


def test_a_serial_lookup_resolves_its_title() -> None:
    with FIXTURE_SOURCES[PS1_SERIAL_TABLE].open() as f:
        serial, entry = next(iter(json.load(f).items()))

    assert fixture_get(PS1_SERIAL_TABLE, serial)["title"] == entry["title"]


def test_an_unknown_key_reads_as_none() -> None:
    assert fixture_get(MAME_TABLE, "not-a-real-set") is None


def test_a_known_bios_verifies_by_name_against_the_store() -> None:
    with KNOWN_BIOS_FILE.open() as f:
        dump = json.load(f)["gb:gb_bios.bin"]

    assert Firmware.verify_file_hashes(
        platform_slug="gb",
        file_name="gb_bios.bin",
        file_size_bytes=int(dump["size"]),
        md5_hash="",
        sha1_hash="",
        crc_hash=dump["crc"],
    )


def test_the_store_is_built_once_and_named_after_its_sources(
    isolated_fixture_store: Path,
) -> None:
    store = fixture_store.fixture_store()

    assert store.path.parent == isolated_fixture_store
    assert store.revision == fixture_store._sources_digest()
    assert fixture_store.fixture_store() is store


def test_a_store_deleted_after_its_build_is_rebuilt_on_read(
    isolated_fixture_store: Path,
) -> None:
    fixture_store.fixture_store().path.unlink()
    with FIXTURE_SOURCES[MAME_TABLE].open() as f:
        key, value = next(iter(json.load(f).items()))

    assert fixture_get(MAME_TABLE, key) == value


def test_changed_sources_get_a_store_of_their_own(
    isolated_fixture_store: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = fixture_store.fixture_store()

    edited = tmp_path / "mame_index.json"
    edited.write_text(json.dumps({"pacman": {"description": "Pac-Man (edited)"}}))
    monkeypatch.setitem(FIXTURE_SOURCES, MAME_TABLE, edited)
    fixture_store.fixture_store.cache_clear()

    second = fixture_store.fixture_store()

    assert second.path != first.path
    assert not first.path.exists()
    assert second.get(MAME_TABLE, "pacman") == {"description": "Pac-Man (edited)"}
