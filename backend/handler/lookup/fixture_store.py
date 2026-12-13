"""The lookup indexes RomM ships as JSON, built on first use into a SQLite file
named after a hash of its sources."""

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any, Final

from config import CACHE_BASE_PATH
from handler.lookup.dump_store import DumpStore

_METADATA_FIXTURES_DIR: Final = Path(__file__).parents[1] / "metadata" / "fixtures"
_MODEL_FIXTURES_DIR: Final = Path(__file__).parents[2] / "models" / "fixtures"

MAME_TABLE: Final = "mame"
SCUMMVM_TABLE: Final = "scummvm"
PS2_OPL_TABLE: Final = "ps2_opl"
PS1_SERIAL_TABLE: Final = "ps1_serial"
PS2_SERIAL_TABLE: Final = "ps2_serial"
PSP_SERIAL_TABLE: Final = "psp_serial"
KNOWN_BIOS_TABLE: Final = "known_bios"

KNOWN_BIOS_FILE: Final = _MODEL_FIXTURES_DIR / "known_bios_files.json"

FIXTURE_SOURCES: Final[dict[str, Path]] = {
    MAME_TABLE: _METADATA_FIXTURES_DIR / "mame_index.json",
    SCUMMVM_TABLE: _METADATA_FIXTURES_DIR / "scummvm_index.json",
    PS2_OPL_TABLE: _METADATA_FIXTURES_DIR / "ps2_opl_index.json",
    PS1_SERIAL_TABLE: _METADATA_FIXTURES_DIR / "ps1_serial_index.json",
    PS2_SERIAL_TABLE: _METADATA_FIXTURES_DIR / "ps2_serial_index.json",
    PSP_SERIAL_TABLE: _METADATA_FIXTURES_DIR / "psp_serial_index.json",
    KNOWN_BIOS_TABLE: KNOWN_BIOS_FILE,
}

FIXTURE_STORE_DIR: Final = Path(CACHE_BASE_PATH) / "fixtures"


def _sources_digest() -> str:
    digest = hashlib.sha256()
    for table, path in sorted(FIXTURE_SOURCES.items()):
        digest.update(table.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


@cache
def fixture_store() -> DumpStore:
    """Return the fixture store for this image's sources, building it if no process has yet."""
    store = DumpStore(
        FIXTURE_STORE_DIR, "fixtures", _sources_digest(), tuple(FIXTURE_SOURCES)
    )
    if not store.exists():
        with store.build() as writer:
            for table, path in FIXTURE_SOURCES.items():
                with path.open() as f:
                    for key, value in json.load(f).items():
                        writer.put(table, key, value)

    return store


def fixture_get(table: str, key: str) -> Any:
    """Read one fixture record, or None when the key is not in the index."""
    store = fixture_store()
    if not store.exists():
        # A tmp cleaner can delete the file long after this process built it.
        fixture_store.cache_clear()
        store = fixture_store()

    return store.get(table, key)
