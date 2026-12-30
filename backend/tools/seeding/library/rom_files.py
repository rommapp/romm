import random
from typing import Any

from tools.seeding.chance import Ids, rand_hex
from tools.seeding.library.roms import Game, NewRom, Shelf

from models.base import compute_file_name_parts
from models.rom import RomFileCategory, compute_derived_columns, compute_full_path_hash

SUBFOLDERS = {
    RomFileCategory.SOUNDTRACK: "soundtrack",
    RomFileCategory.MANUAL: "manual",
}


def file_row(
    ids: Ids,
    game: Game,
    category: RomFileCategory,
    file_name: str,
    size: int,
) -> dict[str, Any]:
    return {
        "id": ids.take("rom_files"),
        "rom_id": game.id,
        "file_name": file_name,
        "file_path": game.folder,
        "file_size_bytes": size,
        "last_modified": game.created.timestamp(),
        "crc_hash": None,
        "md5_hash": None,
        "sha1_hash": None,
        "ra_hash": None,
        "chd_sha1_hash": None,
        "archive_members": None,
        "category": category,
        "missing_from_fs": False,
        "created_at": game.created,
        "updated_at": game.created,
    }


def disc_files(rng: random.Random, ids: Ids, game: Game) -> list[dict[str, Any]]:
    ext = game.extension
    n_files = rng.randint(2, 4) if game.multi_disc else 1
    rows = []
    for disc in range(n_files):
        if n_files > 1:
            file_name = f"{game.facts['title']} (Disc {disc + 1}).{ext}"
            size = game.size // n_files
        else:
            file_name, size = game.fs_name, game.size
        row = file_row(ids, game, RomFileCategory.GAME, file_name, size)
        row["crc_hash"] = rand_hex(rng, 4) if game.hashable else None
        row["md5_hash"] = rand_hex(rng, 16) if game.hashable else None
        row["sha1_hash"] = rand_hex(rng, 20) if game.hashable else None
        row["ra_hash"] = rand_hex(rng, 16) if game.has_ra else None
        row["chd_sha1_hash"] = rand_hex(rng, 20) if ext == "chd" else None
        rows.append(row)
    return rows


def as_folder(shelf: Shelf, rom: NewRom, files: list[dict[str, Any]]) -> None:
    game, row = rom.game, rom.row
    used_names = shelf.fs_names_by_platform[game.platform["id"]]
    stem = row["fs_name_no_ext"]
    folder_name, copy = stem, 2
    while folder_name in used_names:
        folder_name, copy = f"{stem} (v{copy})", copy + 1
    used_names.add(folder_name)

    parts = compute_file_name_parts(folder_name)
    row.update(
        fs_name=folder_name,
        fs_name_no_tags=parts.no_tags,
        fs_name_no_ext=parts.no_ext,
        fs_extension=parts.extension,
        full_path_hash=compute_full_path_hash(game.folder, folder_name),
    )
    row.update(compute_derived_columns(row))
    game.fs_name = folder_name

    root = f"{game.folder}/{folder_name}"
    for file in files:
        subfolder = SUBFOLDERS.get(file["category"])
        file["file_path"] = f"{root}/{subfolder}" if subfolder else root
