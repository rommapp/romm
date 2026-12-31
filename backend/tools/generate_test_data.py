#!/usr/bin/env python3
"""Generate a large, prod-like RomM library for load and UI testing.

Builds platforms, users, devices, firmware, roms (with per-provider fake
metadata), rom files, tagged soundtracks, saves, states, screenshots, notes,
play stats, collections and sync data, then bulk-inserts everything.

Run from the backend directory:

    uv run tools/generate_test_data.py --roms 100000
    uv run tools/generate_test_data.py --roms 2000 --image-fidelity 2   # real cover sizes, debug art
    uv run tools/generate_test_data.py --roms 500 --image-fidelity 3    # real file weights too

The script talks straight to the database configured by the usual env vars
(DB_HOST, DB_NAME, ...). It assigns primary keys explicitly so foreign keys
can be wired without round-trips, which keeps it fast at six-figure scale.
This is a TEST tool: point it at a throwaway/dev database, not production.

The pieces live in `tools/seeding/`; this file only decides their order.
Flags and examples: --help. Guide: DEVELOPER_SETUP.md, "Seeding a test library".
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
import traceback
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any

# Allow running as `python3 tools/generate_test_data.py` from backend/.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from redis.exceptions import RedisError  # noqa: E402
from sqlalchemy import event, func, select  # noqa: E402
from sqlalchemy.exc import OperationalError, SQLAlchemyError  # noqa: E402
from tools.seeding import marker, preflight  # noqa: E402
from tools.seeding.chance import Ids  # noqa: E402
from tools.seeding.cli import parse_args  # noqa: E402
from tools.seeding.database import (  # noqa: E402
    advance_sequences,
    analyze,
    bulk_insert,
    pin_utc_listener,
    wipe,
)
from tools.seeding.images.art import RomImageJob, draw_rom_images  # noqa: E402
from tools.seeding.images.screenshots import screenshot_rows  # noqa: E402
from tools.seeding.library.collections import (  # noqa: E402
    collection_rows,
    smart_collection_rows,
)
from tools.seeding.library.firmware import (  # noqa: E402
    firmware_files,
    firmware_rows,
)
from tools.seeding.library.manuals import manual_file  # noqa: E402
from tools.seeding.library.music import soundtrack  # noqa: E402
from tools.seeding.library.platforms import (  # noqa: E402
    build_platform_pool,
    platform_rows,
)
from tools.seeding.library.rom_files import as_folder, disc_files  # noqa: E402
from tools.seeding.library.roms import Shelf, new_rom  # noqa: E402
from tools.seeding.player_data import seed_player_data  # noqa: E402
from tools.seeding.problems import (  # noqa: E402
    DOCS,
    SeedError,
    message,
    origin,
    reason,
    step,
    while_doing,
)
from tools.seeding.saves.saves import save_rows  # noqa: E402
from tools.seeding.saves.states import state_rows  # noqa: E402
from tools.seeding.users.accounts import (  # noqa: E402
    PERSONAS,
    persona_rows,
    user_rows,
)
from tools.seeding.users.devices import (  # noqa: E402
    devices_and_tokens,
    sync_session_rows,
)
from tools.seeding.users.notes import note_rows  # noqa: E402
from tools.seeding.users.play import (  # noqa: E402
    play_session_rows,
    players_of,
    record_plays,
    regular_session_rows,
    rom_user_row,
)

from handler.database import db_rom_handler  # noqa: E402
from handler.database.base_handler import sync_engine  # noqa: E402
from handler.recommendation import invalidate_all_cached_feeds  # noqa: E402
from models.assets import (  # noqa: E402
    Save,
    Screenshot,
    State,
)
from models.client_token import ClientToken  # noqa: E402
from models.collection import (  # noqa: E402
    Collection,
    CollectionRom,
    SmartCollection,
)
from models.device import Device  # noqa: E402
from models.device_save_sync import DeviceSaveSync  # noqa: E402
from models.firmware import Firmware  # noqa: E402
from models.platform import Platform  # noqa: E402
from models.play_session import PlaySession  # noqa: E402

# NOTE: `roms_metadata` and `sibling_roms` are DB VIEWS, not tables: the
# aggregated metadata and sibling links are derived from each rom's provider
# columns, so we populate those columns instead of inserting into the views
# (and rebuild `rom_sibling_groups` once the ROMs are in).
# `roms_facets` is a real table, but triggers on `roms` fill it in.
from models.rom import Rom, RomFile, RomNote, RomUser, TrackMeta  # noqa: E402
from models.sync_session import SyncSession  # noqa: E402
from models.user import User  # noqa: E402
from utils.database import is_postgresql  # noqa: E402

ID_TABLES = {
    "platforms": Platform,
    "users": User,
    "firmware": Firmware,
    "roms": Rom,
    "rom_files": RomFile,
    "saves": Save,
    "states": State,
    "screenshots": Screenshot,
    "rom_notes": RomNote,
    "rom_user": RomUser,
    "collections": Collection,
    "smart_collections": SmartCollection,
    "sync_sessions": SyncSession,
    "play_sessions": PlaySession,
    "client_tokens": ClientToken,
}


@dataclass
class Run:
    args: argparse.Namespace
    rng: random.Random
    now: datetime
    ids: Ids
    counts: dict[str, int]
    postgresql: bool
    marker_id: int = 0
    rom_users: list[dict[str, Any]] = field(default_factory=list)

    @property
    def facts(self) -> dict[str, Any]:
        return {"seed": self.args.seed, "roms": self.args.roms}


@dataclass
class People:
    rows: list[dict[str, Any]]
    ids: list[int]
    personas: list[dict[str, Any]]
    devices: dict[int, list[str]]


@dataclass
class Batch:
    roms: list[dict[str, Any]] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)
    tracks: list[dict[str, Any]] = field(default_factory=list)
    rom_users: list[dict[str, Any]] = field(default_factory=list)
    saves: list[dict[str, Any]] = field(default_factory=list)
    states: list[dict[str, Any]] = field(default_factory=list)
    screenshots: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    device_syncs: list[dict[str, Any]] = field(default_factory=list)
    image_jobs: list[RomImageJob] = field(default_factory=list)


@contextmanager
def _image_pool(args: argparse.Namespace) -> Iterator[ProcessPoolExecutor | None]:
    if args.dry_run or args.image_workers <= 1:
        yield None
        return
    pool = ProcessPoolExecutor(args.image_workers)
    try:
        yield pool
    except BaseException:
        pool.shutdown(cancel_futures=True)
        raise
    pool.shutdown()


def _plan(args: argparse.Namespace) -> str:
    def where(path: str, on: bool) -> str:
        return path if on and not args.dry_run else "not written"

    rows = "EMPTIES the seeded tables first" if args.wipe else "adds to what is there"
    return "\n".join(
        (
            f"Database:          {sync_engine.url.render_as_string(hide_password=True)}",
            f"Rows:              {'not written' if args.dry_run else rows}",
            f"Cover art:         {where(args.resources_path, args.images)}",
            f"Saves and states:  {where(args.assets_path, args.files)}",
            f"Game files:        {where(args.library_path, args.files)}",
        )
    )


def _explain(exc: Exception) -> str:
    again = "Fix it, then run again with --wipe to clear what was half seeded"
    if isinstance(exc, OperationalError):
        return message(
            "cannot-connect",
            f"{reason(exc)}{while_doing(exc)}",
            "Check DB_HOST, DB_PORT, DB_USER, DB_PASSWD and ROMM_DB_DRIVER, and that "
            "the database is running. If the seed had started writing, run again "
            "with --wipe",
        )
    if isinstance(exc, SQLAlchemyError):
        return message("database-error", f"{reason(exc)}{while_doing(exc)}", again)
    return message(
        "unexpected", f"{origin(exc)}: {reason(exc)}{while_doing(exc)}", again
    )


def _check() -> int:
    print(f"Database: {sync_engine.url.render_as_string(hide_password=True)}")
    preflight.database()
    with sync_engine.connect() as conn:
        facts = marker.latest(conn)
    if facts is None:
        print("No seed is recorded here.")
        return 1
    run = f"--seed {facts['seed']} --roms {facts['roms']}"
    if not facts["finished"]:
        print(f"The last seed ({run}) did not finish. Run it again with --wipe.")
        return 1
    print(f"The last seed ({run}) finished.")
    return 0


def main() -> int:
    args = parse_args()
    pin_utc = pin_utc_listener(is_postgresql(sync_engine))
    event.listen(sync_engine, "connect", pin_utc)
    try:
        if args.check:
            return _check()
        print(_plan(args), flush=True)
        with step("checking the setup"):
            preflight.check(args)
        with _image_pool(args) as image_pool:
            return _seed(args, image_pool)
    except SeedError as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run again with --wipe to start clean.", file=sys.stderr)
        return 130
    except Exception as exc:
        if not isinstance(exc, SQLAlchemyError):
            traceback.print_exc()
        print(_explain(exc), file=sys.stderr)
        return 1
    finally:
        event.remove(sync_engine, "connect", pin_utc)
        # Pooled connections keep the pinned time zone, so close them with the listener.
        sync_engine.dispose()


def _first_ids(args: argparse.Namespace, postgresql: bool) -> dict[str, int]:
    starts = {name: 1 for name in ID_TABLES}
    if args.dry_run:
        return starts
    with sync_engine.connect() as conn:
        if args.wipe:
            wipe(conn, postgresql)
            conn.commit()
        for name, model in ID_TABLES.items():
            current = conn.execute(select(func.max(model.__table__.c.id))).scalar()
            starts[name] = (current or 0) + 1
    return starts


def _seed_people(run: Run, platforms: list[dict[str, Any]]) -> People:
    from handler.auth.base_handler import auth_handler

    args, rng, ids, now = run.args, run.rng, run.ids, run.now
    pw_hash = auth_handler.get_password_hash(args.password)

    platform_values = platform_rows(ids, platforms, now)
    users = user_rows(rng, ids, args.users, pw_hash, now)
    user_ids = [row["id"] for row in users]
    # Outside user_ids and the rng, so a persona changes no other seeded row.
    personas = persona_rows(ids, pw_hash, now) if args.users else []
    users.extend(personas)
    devices, tokens, user_devices = devices_and_tokens(rng, ids, user_ids, now)
    firmware = firmware_rows(rng, ids, platforms, now)

    if not args.dry_run:
        preflight.unused_devices([row["id"] for row in devices], args.seed)
        with sync_engine.begin() as conn:
            run.marker_id = marker.start(conn, run.facts)
            bulk_insert(conn, Platform, platform_values)
            bulk_insert(conn, User, users)
            bulk_insert(conn, Device, devices)
            bulk_insert(conn, ClientToken, tokens)
            bulk_insert(conn, Firmware, firmware)
            if run.postgresql:
                advance_sequences(conn)
        if args.files:
            firmware_files(Path(args.library_path), firmware)
    run.counts["platforms"] = len(platform_values)
    run.counts["users"] = len(users)
    run.counts["devices"] = len(devices)
    run.counts["client_tokens"] = len(tokens)
    run.counts["firmware"] = len(firmware)
    return People(users, user_ids, personas, user_devices)


def _add_rom(
    run: Run,
    batch: Batch,
    shelf: Shelf,
    people: People,
    platforms: list[dict[str, Any]],
    weights: list[float],
    first_rom_id: int,
) -> int:
    args, rng, ids, now = run.args, run.rng, run.ids, run.now
    rom = new_rom(rng, ids, shelf, platforms, weights, now, args, first_rom_id)
    game = rom.game
    batch.roms.append(rom.row)
    if rom.image_job:
        batch.image_jobs.append(rom.image_job)

    files = disc_files(rng, ids, game)
    if rng.random() < args.soundtrack_share:
        extra, tracks = soundtrack(rng, ids, game, args.tracks_per_soundtrack)
        files += extra
        batch.tracks += tracks
    if rng.random() < 0.15:
        files.append(manual_file(rng, ids, game))
    if len(files) > 1:
        as_folder(shelf, rom, files)
    batch.files += files

    for number, uid in enumerate(players_of(rng, people.ids)):
        batch.rom_users.append(rom_user_row(rng, ids, game, uid, number == 0, now))
        saves, syncs = save_rows(rng, ids, game, uid, people.devices[uid], now)
        batch.saves += saves
        batch.device_syncs += syncs
        batch.states += state_rows(rng, ids, game, uid)
        batch.screenshots += screenshot_rows(rng, ids, game, uid)
        batch.notes += note_rows(rng, ids, game, uid, number)
    return rom.image_files


def _write_batch(run: Run, batch: Batch) -> None:
    if not run.args.dry_run:
        with sync_engine.begin() as conn:
            # Each rom row carries several KB of metadata JSON, and a
            # 1000-row statement can drop the connection.
            bulk_insert(conn, Rom, batch.roms, chunk=100)
            bulk_insert(conn, RomFile, batch.files)
            bulk_insert(conn, TrackMeta, batch.tracks)
            bulk_insert(conn, Save, batch.saves)
            bulk_insert(conn, State, batch.states)
            bulk_insert(conn, Screenshot, batch.screenshots)
            bulk_insert(conn, RomNote, batch.notes)
            bulk_insert(conn, DeviceSaveSync, batch.device_syncs)
            if run.postgresql:
                advance_sequences(conn)

    run.counts["roms"] += len(batch.roms)
    run.counts["rom_files"] += len(batch.files)
    run.counts["track_meta"] += len(batch.tracks)
    run.rom_users += batch.rom_users
    run.counts["saves"] += len(batch.saves)
    run.counts["states"] += len(batch.states)
    run.counts["screenshots"] += len(batch.screenshots)
    run.counts["rom_notes"] += len(batch.notes)
    run.counts["device_save_sync"] += len(batch.device_syncs)


def _seed_social(run: Run, people: People, rom_ids: range) -> None:
    args, rng, ids, now = run.args, run.rng, run.ids, run.now
    collections, members = collection_rows(
        rng, ids, args.collections, people.ids, rom_ids, now
    )
    smart = smart_collection_rows(rng, ids, args.collections, people.ids, rom_ids, now)
    syncs = sync_session_rows(rng, ids, people.devices, now)
    plays = play_session_rows(
        rng,
        ids,
        args.play_sessions,
        people.ids,
        people.devices,
        rom_ids,
        now,
    )
    for persona in people.personas:
        if persona["username"].startswith("regular_"):
            plays += regular_session_rows(
                random.Random(f"regular {args.seed}"),  # nosec B311 - fake data
                ids,
                persona["id"],
                args.regular_sessions,
                rom_ids,
                now,
            )
    record_plays(ids, run.rom_users, plays)

    if not args.dry_run:
        with sync_engine.begin() as conn:
            bulk_insert(conn, Collection, collections)
            bulk_insert(conn, CollectionRom, members)
            bulk_insert(conn, SmartCollection, smart)
            bulk_insert(conn, SyncSession, syncs)
            bulk_insert(conn, RomUser, run.rom_users)
            bulk_insert(conn, PlaySession, plays)
            if run.postgresql:
                advance_sequences(conn)
    run.counts["collections"] = len(collections)
    run.counts["collections_roms"] = len(members)
    run.counts["smart_collections"] = len(smart)
    run.counts["sync_sessions"] = len(syncs)
    run.counts["play_sessions"] = len(plays)
    run.counts["rom_user"] = len(run.rom_users)


def _seed(args: argparse.Namespace, image_pool: ProcessPoolExecutor | None) -> int:
    rng = random.Random(args.seed)  # nosec B311 - fake data, not security-sensitive
    now = datetime.now(timezone.utc)
    pool = build_platform_pool()
    if args.platforms > len(pool):
        args.platforms = len(pool)
    platforms = rng.sample(pool, k=args.platforms)
    # Zipf-ish weights so a few platforms dominate the library, like prod.
    weights = sorted((rng.random() ** 2 for _ in platforms), reverse=True)

    print(
        f"Seeding {args.roms:,} roms across {len(platforms)} platforms and {args.users} users (seed={args.seed})."
    )
    if args.dry_run:
        print("DRY RUN: nothing will be written.")

    postgresql = is_postgresql(sync_engine)
    with step("reading the existing rows" + (" and wiping" if args.wipe else "")):
        starts = _first_ids(args, postgresql)
    counts = {name: 0 for name in ID_TABLES}
    counts.update(
        {"devices": 0, "collections_roms": 0, "device_save_sync": 0, "track_meta": 0}
    )
    run = Run(args, rng, now, Ids(starts), counts, postgresql)
    with step("seeding users and platforms"):
        people = _seed_people(run, platforms)

    first_rom_id = starts["roms"]
    images_written = 0
    if args.images and not args.dry_run:
        print(f"Writing image files under {args.resources_path}")
    t0 = time.time()
    # Images are planned inline (their paths go into the rows) and drawn per batch.
    drawing: Iterator[None] = iter(())
    shelf = Shelf()
    for batch_start in range(0, args.roms, args.batch_size):
        batch_end = min(batch_start + args.batch_size, args.roms)
        batch = Batch()
        span = f"roms {batch_start + 1} to {batch_end}"
        with step(f"building {span}"):
            for _ in range(batch_start, batch_end):
                images_written += _add_rom(
                    run, batch, shelf, people, platforms, weights, first_rom_id
                )

        # A pool draws this batch while the next one is built; list() waits for the
        # previous batch and re-raises any worker's error.
        previous, drawing = drawing, (
            image_pool.map(draw_rom_images, batch.image_jobs, chunksize=4)
            if image_pool is not None
            else map(draw_rom_images, batch.image_jobs)
        )
        with step("drawing cover art"):
            list(previous)

        with step(f"writing {span}"):
            _write_batch(run, batch)
        rate = batch_end / max(time.time() - t0, 1e-6)
        print(f"  roms {batch_end:,}/{args.roms:,}  ({rate:,.0f}/s)", flush=True)

    rom_id_last = run.ids.take("roms") - 1  # next free id - 1 == last assigned
    with step("seeding collections and play history"):
        _seed_social(run, people, range(first_rom_id, rom_id_last + 1))

    with step("drawing cover art"):
        list(drawing)

    if not args.dry_run:
        with step("adding saves and player data"), sync_engine.begin() as conn:
            seed_player_data(
                conn,
                bulk_insert,
                seed=args.seed,
                now=now,
                user_ids=people.ids,
                first_rom_id=first_rom_id,
                assets=Path(args.assets_path) if args.files else None,
                library=Path(args.library_path) if args.files else None,
                draw=partial(image_pool.map, chunksize=16) if image_pool else map,
            )
            if postgresql:
                advance_sequences(conn)

    # The handlers group siblings on each ROM write, which the bulk insert skips.
    if not args.dry_run:
        with step("grouping siblings and analyzing"):
            db_rom_handler.rebuild_sibling_groups()
            analyze(postgresql)

    # Rows written straight to the database don't rotate the gallery and feed
    # caches in Redis, so rotate them here.
    if not args.dry_run:
        try:
            db_rom_handler.invalidate_filter_values_cache()
            invalidate_all_cached_feeds()
        except RedisError as exc:
            print(
                f"Warning: could not rotate the gallery cache ({exc}); "
                "the seed is saved, but the gallery may show old lists until it is.",
                file=sys.stderr,
            )

    if not args.dry_run:
        with step("marking the seed as finished"), sync_engine.begin() as conn:
            marker.finish(conn, run.marker_id, run.facts)

    _report(run, people, time.time() - t0, images_written)
    return 0


def _report(run: Run, people: People, elapsed: float, images_written: int) -> None:
    args = run.args
    print("\nDone in %.1fs. Row counts:" % elapsed)
    for name in sorted(run.counts):
        print(f"  {name:<20} {run.counts[name]:>12,}")
    if args.images:
        label = "image files (planned)" if args.dry_run else "image files"
        print(f"  {label:<20} {images_written:>12,}")
    if not args.dry_run and people.rows:
        print(
            f"\nLogin with username '{people.rows[0]['username']}' "
            "and the password passed via --password (default: 'password')."
        )
        for row in people.personas:
            print(
                f"  {row['username']}: {PERSONAS[row['username'].split('_')[0]].about}"
            )
    print(f"\nWhat was seeded and how to use it: {DOCS}")


if __name__ == "__main__":
    raise SystemExit(main())
