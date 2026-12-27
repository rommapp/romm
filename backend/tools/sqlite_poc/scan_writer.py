"""Write like a scan for a number of seconds, through the scanner's own handlers."""

import json
import os
import statistics
import sys
import time
from collections.abc import Callable
from typing import Any

from tools.sqlite_poc import common

os.environ.update(common.environment(sys.argv[1]))
os.chdir(common.BACKEND)
sys.path.insert(0, str(common.BACKEND))

from sqlalchemy import delete, func, select  # noqa: E402

from handler.database import db_collection_handler, db_rom_handler  # noqa: E402
from handler.database.base_handler import sync_session  # noqa: E402
from models.rom import Rom, RomFile  # noqa: E402

BLOBS = [
    "igdb_metadata",
    "ss_metadata",
    "moby_metadata",
    "launchbox_metadata",
    "hasheous_metadata",
]
PREFIX = "pocscan-"
FOLDER = "roms/poc"


class ScanWriter:
    def __init__(self) -> None:
        self.timings: dict[str, list[float]] = {}
        self.errors: dict[str, int] = {}
        with sync_session.begin() as session:
            self.platform_id = session.scalars(
                select(Rom.platform_id)
                .group_by(Rom.platform_id)
                .order_by(func.count().desc(), Rom.platform_id)
                .limit(1)
            ).one()
            of_platform = Rom.platform_id == self.platform_id
            self.templates = [
                ({blob: getattr(rom, blob) for blob in BLOBS}, rom.name)
                for rom in session.scalars(
                    select(Rom)
                    .where(Rom.igdb_metadata.isnot(None), of_platform)
                    .order_by(Rom.id)
                    .limit(200)
                ).all()
            ]
            self.existing = session.scalars(
                select(Rom.id).where(~of_platform).order_by(Rom.id)
            ).all()
            self.paths = [
                f"{path}/{name}"
                for path, name in session.execute(
                    select(Rom.fs_path, Rom.fs_name).where(of_platform)
                ).all()
            ]

    def timed[T](self, step: str, action: Callable[[], T]) -> T | None:
        started = time.perf_counter()
        try:
            return action()
        except Exception as error:
            key = f"{step}: {type(error).__name__}: {str(error)[:120]}"
            self.errors[key] = self.errors.get(key, 0) + 1
            return None
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            self.timings.setdefault(step, []).append(elapsed)

    def insert(self, number: int) -> None:
        blobs, title = self.templates[number % len(self.templates)]
        name = f"{PREFIX}{number}.zip"
        attributes = {
            "fs_name": name,
            "fs_path": FOLDER,
            "platform_id": self.platform_id,
            "name": f"{title} {number}",
            "regions": ["USA"],
            "languages": ["En"],
            "tags": [],
        }
        rom = self.timed("insert", lambda: db_rom_handler.add_rom(Rom(**attributes)))
        if rom is None:
            return
        scanned = Rom(id=rom.id, **attributes, **blobs)
        self.timed("save metadata", lambda: db_rom_handler.add_rom(scanned))
        file = RomFile(
            file_name=name,
            file_path=FOLDER,
            file_size_bytes=1_000_000 + number,
            last_modified=1_700_000_000.0 + number,
            crc_hash=f"{number:08x}",
            md5_hash=f"{number:032x}",
            sha1_hash=f"{number:040x}",
        )
        self.timed("sync files", lambda: db_rom_handler.sync_rom_files(rom.id, [file]))

    def update(self, number: int) -> None:
        rom_id = self.existing[number % len(self.existing)]
        rom = self.timed("read", lambda: db_rom_handler.get_rom_simple(rom_id))
        if rom is None:
            return
        changes = {"igdb_metadata": {**(rom.igdb_metadata or {}), "poc": number}}
        self.timed("update", lambda: db_rom_handler.update_rom(rom_id, changes))

    def run(self, seconds: float) -> dict[str, Any]:
        started, done = time.perf_counter(), 0
        self.timed(
            "mark missing",
            lambda: db_rom_handler.mark_missing_roms(self.platform_id, self.paths),
        )
        while time.perf_counter() - started < seconds:
            self.update(done) if done % 2 else self.insert(done)
            done += 1
        elapsed = time.perf_counter() - started
        self.timed("smart collections", db_collection_handler.refresh_smart_collections)
        return {
            "roms_per_s": round(done / elapsed, 1),
            "errors": self.errors,
            "steps_ms": {
                step: {
                    "count": len(values),
                    "p50": round(statistics.median(values), 1),
                    "max": round(max(values), 1),
                }
                for step, values in self.timings.items()
            },
        }


def main() -> None:
    try:
        print(json.dumps(ScanWriter().run(float(sys.argv[2]))))
    finally:
        with sync_session.begin() as session:
            session.execute(delete(Rom).where(Rom.fs_name.like(f"{PREFIX}%")))


if __name__ == "__main__":
    main()
