import hashlib
import os
import re
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, bindparam, select, update
from tools.seeding.database import table
from tools.seeding.images.art import picture
from tools.seeding.library.tunes import track_audio

from models.base import compute_file_name_parts

MARKER = "ROMM SEED FILE. Not a real file. Safe to delete."
PREFIX = "SEED"


def label(**facts: Any) -> bytes:
    lines = [MARKER, *(f"{key}: {value}" for key, value in facts.items())]
    return ("\n".join(lines) + "\n").encode()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].rstrip("-")


def seed_name(kind: str, number: int, extension: str, *fields: str) -> str:
    return "_".join([PREFIX, f"{kind}-{number}", *fields]) + f".{extension}"


def write_new(path: Path, content: bytes) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def write_shared(path: Path, content: bytes, written: dict[bytes, Path]) -> None:
    if not path.exists():
        source = written.setdefault(content, path)
        if source != path:
            path.parent.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                os.link(source, path)
    write_new(path, content)


def games_by_id(conn: Connection) -> dict[int, Any]:
    roms, platforms = table("roms"), table("platforms")
    return {
        r.id: r
        for r in conn.execute(
            select(
                roms.c.id, roms.c.name, roms.c.missing_from_fs, platforms.c.slug
            ).join_from(roms, platforms, roms.c.platform_id == platforms.c.id)
        ).all()
    }


def label_assets(
    conn: Connection,
    name: str,
    users: list[int],
    assets: Path | None,
    draw: Callable[..., Any] = map,
) -> list[dict[str, Any]]:
    source = table(name)
    kind = name.rstrip("s")
    rows = [
        dict(r)
        for r in conn.execute(
            select(source).where(source.c.user_id.in_(users)).order_by(source.c.id)
        )
        .mappings()
        .all()
    ]
    games = games_by_id(conn)
    names: list[str] = []
    contents: list[bytes] = []
    for row in rows:
        game = games[row["rom_id"]]
        slot = row.get("slot")
        extension = "png" if name == "screenshots" else row["file_extension"]
        fields = [game.slug, f"rom-{game.id}", f"user-{row['user_id']}"]
        if slot:
            fields.append(f"slot-{slot}")
        file_name = seed_name(
            kind, row["id"], extension, *fields, slug(game.name or "")
        )
        names.append(file_name)
        contents.append(
            label(
                file=file_name,
                kind=kind,
                id=row["id"],
                system=game.slug,
                title=game.name,
                rom_id=game.id,
                user_id=row["user_id"],
                slot=slot,
                emulator=row.get("emulator"),
            )
        )
    if name == "screenshots":
        contents = list(draw(picture, [row["rom_id"] for row in rows], contents))

    renames: list[dict[str, Any]] = []
    for row, file_name, content in zip(rows, names, contents, strict=True):
        parts = compute_file_name_parts(file_name)
        changes: dict[str, Any] = {
            "file_name": file_name,
            "file_name_no_tags": parts.no_tags,
            "file_name_no_ext": parts.no_ext,
            "file_extension": parts.extension,
            "file_size_bytes": len(content),
            "updated_at": row["updated_at"],
        }
        if "content_hash" in source.c:
            changes["content_hash"] = hashlib.md5(
                content, usedforsecurity=False
            ).hexdigest()
        renames.append({"row_id": row["id"], **changes})
        row.update(changes)
        if assets:
            write_new(assets / row["file_path"] / file_name, content)
    if renames:
        conn.execute(update(source).where(source.c.id == bindparam("row_id")), renames)
    return rows


def game_files(conn: Connection, library: Path | None, first_rom_id: int) -> None:
    if not library:
        return
    files = table("rom_files")
    games = games_by_id(conn)
    tracks = table("track_meta")
    numbers = {
        row.rom_file_id: row.track
        for row in conn.execute(select(tracks.c.rom_file_id, tracks.c.track)).all()
    }
    sounds: dict[bytes, Path] = {}
    for row in conn.execute(
        select(files.c.id, files.c.rom_id, files.c.file_path, files.c.file_name).where(
            files.c.rom_id >= first_rom_id
        )
    ).all():
        game = games[row.rom_id]
        if game.missing_from_fs:
            continue
        path = library / row.file_path / row.file_name
        if row.id in numbers and path.suffix == ".wav":
            write_shared(path, track_audio(numbers[row.id]), sounds)
            continue
        write_new(
            path,
            label(
                file=row.file_name,
                kind="rom",
                id=row.id,
                system=game.slug,
                title=game.name,
                rom_id=game.id,
            ),
        )
