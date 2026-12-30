import random
from datetime import datetime
from pathlib import Path
from typing import Any

from tools.seeding.chance import Ids, rand_hex
from tools.seeding.files import label, write_new

from config.config_manager import config_manager as cm
from models.base import compute_file_name_parts


def firmware_rows(
    rng: random.Random, ids: Ids, platforms: list[dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    rows = []
    for p in platforms:
        for _ in range(rng.randint(0, 4)):
            fid = ids.take("firmware")
            fname = f"{p['slug']}_bios_{rand_hex(rng, 2)}.bin"
            parts = compute_file_name_parts(fname)
            rows.append(
                {
                    "id": fid,
                    "platform_id": p["id"],
                    "file_name": fname,
                    "file_name_no_tags": parts.no_tags,
                    "file_name_no_ext": parts.no_ext,
                    "file_extension": parts.extension,
                    "file_path": cm.get_config().firmware_structure.firmware_dir(
                        p["slug"]
                    ),
                    "file_size_bytes": rng.randint(1024, 4 * 1024 * 1024),
                    "crc_hash": rand_hex(rng, 4),
                    "md5_hash": rand_hex(rng, 16),
                    "sha1_hash": rand_hex(rng, 20),
                    "is_verified": rng.random() < 0.7,
                    "missing_from_fs": False,
                    "created_at": now,
                    "updated_at": now,
                }
            )
    return rows


def firmware_files(library: Path, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        content = label(file=row["file_name"], kind="firmware", id=row["id"])
        write_new(library / row["file_path"] / row["file_name"], content)
