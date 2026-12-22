"""Packs a user's saves, states, screenshots and memory cards into one zip."""

import io
import json
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Final

from sqlalchemy import RowMapping

from handler.auth.rom_visibility import RomVisibilityFilter
from handler.database import db_save_data_handler
from handler.filesystem import fs_asset_handler
from logger.logger import log
from models.base import compute_file_name_no_ext
from utils import get_version
from utils.datetime import to_utc
from utils.filesystem import fit_filename, sanitize_filename

MANIFEST_NAME: Final = "manifest.json"
MANIFEST_VERSION: Final = 1
REMOVED_GAMES_FOLDER: Final = "removed_games"
CHUNK_SIZE: Final = 1024 * 1024


@dataclass(frozen=True)
class ExportFile:
    """One stored file, where it goes in the archive, and its manifest entry."""

    source: str
    archive_path: str
    entry: dict[str, Any]


class _ChunkBuffer(io.RawIOBase):
    """A write-only stream whose `drain` returns the bytes written since the last call."""

    def __init__(self) -> None:
        self._pending = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        self._pending += data
        return len(data)

    def drain(self) -> bytes:
        chunk = bytes(self._pending)
        self._pending.clear()
        return chunk


def _path_part(name: str) -> str:
    try:
        # A card's name is free text, and the sanitizer drops everything before a slash.
        return fit_filename(sanitize_filename(name.replace("/", "-")), "")
    except ValueError:
        return "_"


def _unique_path(parts: Sequence[str | None], taken: set[str]) -> str:
    """Join `parts` into a path, and number the file when the path is taken."""
    # Windows and macOS would merge paths that differ only by case.
    path = PurePosixPath(*(_path_part(part) for part in parts if part))
    candidate = path
    number = 2
    while str(candidate).casefold() in taken:
        candidate = path.with_name(fit_filename(path.stem, f" ({number}){path.suffix}"))
        number += 1
    taken.add(str(candidate).casefold())
    return str(candidate)


def _export_file(
    kind: str, row: RowMapping, parts: Sequence[str | None], taken: set[str]
) -> ExportFile:
    path = _unique_path((*parts, row["file_name"]), taken)
    entry: dict[str, Any] = {
        "path": path,
        "type": kind,
        "file_name": row["file_name"],
        "updated_at": to_utc(row["updated_at"]).isoformat(),
    }
    for key in ("emulator", "core", "slot", "card_name", "platform"):
        if key in row:
            entry[key] = row[key]
    if row.get("rom_fs_name") is not None:
        entry["rom"] = {
            "name": row["rom_name"],
            "fs_name": row["rom_fs_name"],
            "crc_hash": row["rom_crc"],
            "md5_hash": row["rom_md5"],
            "sha1_hash": row["rom_sha1"],
        }
    return ExportFile(f"{row['file_path']}/{row['file_name']}", path, entry)


def collect_save_data(
    user_id: int, *, visibility: RomVisibilityFilter
) -> list[ExportFile]:
    """List the user's files, each with its path in the archive."""
    taken = {MANIFEST_NAME}
    files: list[ExportFile] = []
    for kind, get_rows in (
        ("save", db_save_data_handler.get_saves),
        ("state", db_save_data_handler.get_states),
        ("screenshot", db_save_data_handler.get_screenshots),
    ):
        files.extend(
            _export_file(
                kind,
                row,
                (
                    row["platform"],
                    row["rom_fs_name_no_ext"],
                    f"{kind}s",
                    row.get("emulator"),
                ),
                taken,
            )
            for row in get_rows(user_id, visibility=visibility)
        )
    for kind, get_removed in (
        ("save", db_save_data_handler.get_removed_game_saves),
        ("state", db_save_data_handler.get_removed_game_states),
    ):
        files.extend(
            _export_file(
                kind,
                row,
                (
                    REMOVED_GAMES_FOLDER,
                    row["platform"],
                    # Only a file synced under a channel still names its game.
                    compute_file_name_no_ext(row["rom_fs_name"] or "unknown"),
                    f"{kind}s",
                    row["emulator"],
                ),
                taken,
            )
            for row in get_removed(user_id, visibility=visibility)
        )
    files.extend(
        _export_file(
            "memory_card",
            row,
            ("memory_cards", row["emulator"], row["card_name"]),
            taken,
        )
        for row in db_save_data_handler.get_memory_card_versions(
            user_id, visibility=visibility
        )
    )
    return files


def stream_save_data(files: Sequence[ExportFile]) -> Iterator[bytes]:
    """Yield the zip as it is written, so no copy of it is kept on disk or in memory."""
    buffer = _ChunkBuffer()
    exported: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            try:
                path = fs_asset_handler.validate_path(file.source)
                info = zipfile.ZipInfo.from_file(
                    path, file.archive_path, strict_timestamps=False
                )
                source = path.open("rb")
            except (OSError, ValueError) as exc:
                log.warning(f"Left {file.source} out of a save data export: {exc}")
                missing.append(file.entry)
                continue
            info.compress_type = zipfile.ZIP_DEFLATED
            with source, archive.open(info, "w") as target:
                try:
                    while chunk := source.read(CHUNK_SIZE):
                        target.write(chunk)
                        if data := buffer.drain():
                            yield data
                except OSError as exc:
                    # The bytes already sent stay in the zip, but the file isn't whole.
                    log.warning(f"Cut {file.source} short in an export: {exc}")
                    missing.append(file.entry)
                    continue
            exported.append(file.entry)

        # Written last, once it is known which files are missing.
        archive.writestr(
            MANIFEST_NAME,
            json.dumps(
                {
                    "version": MANIFEST_VERSION,
                    "romm_version": get_version(),
                    "exported_at": datetime.now(UTC).isoformat(),
                    "files": exported,
                    "missing": missing,
                },
                indent=2,
                ensure_ascii=False,
            ),
        )
    yield buffer.drain()
