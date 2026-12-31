import argparse
import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from tools.seeding.catalog.facts import make_facts
from tools.seeding.catalog.metadata import (
    build_flashpoint_metadata,
    build_hasheous_metadata,
    build_hltb_metadata,
    build_igdb_metadata,
    build_launchbox_metadata,
    build_moby_metadata,
    build_ra_metadata,
    build_ss_metadata,
)
from tools.seeding.catalog.pools import REGIONS
from tools.seeding.chance import Ids, rand_hex, rand_past
from tools.seeding.images.art import (
    RomCaption,
    RomImageJob,
    plan_rom_images,
    rom_fidelity,
)

from config.config_manager import config_manager as cm
from models.base import compute_file_name_parts
from models.rom import (
    compute_derived_columns,
    compute_full_path_hash,
    compute_name_sort_key,
)


@dataclass
class Shelf:
    # Tracks the last standalone rom per platform so a fraction of later roms
    # can reuse its igdb_id, surfacing them as regional siblings via the view.
    sibling_seed: dict[int, dict[str, Any]] = field(default_factory=dict)
    # Guards the unique (platform_id, fs_name) index across every batch.
    fs_names_by_platform: dict[int, set[str]] = field(default_factory=dict)
    games_dirs: dict[str, str] = field(default_factory=dict)

    def games_dir(self, slug: str) -> str:
        if slug not in self.games_dirs:
            structure = cm.get_config().default_structure
            self.games_dirs[slug] = structure.games_dir(slug)
        return self.games_dirs[slug]


@dataclass
class Game:
    id: int
    platform: dict[str, Any]
    facts: dict[str, Any]
    extension: str
    fs_name: str
    multi_disc: bool
    size: int
    created: datetime
    hashable: bool
    has_ra: bool
    folder: str


@dataclass
class NewRom:
    game: Game
    row: dict[str, Any]
    image_job: RomImageJob | None
    image_files: int


def new_rom(
    rng: random.Random,
    ids: Ids,
    shelf: Shelf,
    platforms: list[dict[str, Any]],
    weights: list[float],
    now: datetime,
    args: argparse.Namespace,
    first_rom_id: int,
) -> NewRom:
    platform = rng.choices(platforms, weights=weights, k=1)[0]
    rid = ids.take("roms")

    # Some roms are a different region/revision of a prior game on the
    # same platform: reuse its facts + igdb_id so the sibling view links
    # them, exactly like a real multi-region library.
    seed = shelf.sibling_seed.get(platform["id"])
    is_sibling = seed is not None and rng.random() < 0.07
    if seed and is_sibling:
        f = dict(seed["facts"])
        f["region"] = rng.choice(REGIONS)
        f["revision"] = f"Rev {rng.randint(1, 3)}" if rng.random() < 0.3 else None
    else:
        f = make_facts(rng, platform)
    ext = rng.choice(platform["extensions"])

    # Named the way No-Intro and Redump name dumps.
    tags = f" ({f['region']})"
    if f["region"] == "Europe" and len(f["languages"]) > 1:
        tags += f" ({','.join(lang.title() for lang in f['languages'])})"
    if f["revision"]:
        tags += f" ({f['revision']})"
    dump_title = f["title"].replace(": ", " - ")
    fs_name = f"{dump_title}{tags}.{ext}"[:445]
    # `roms` is uniquely indexed on (platform_id, fs_name) and the title
    # pools are small enough to collide, so disambiguate repeats.
    used_names = shelf.fs_names_by_platform.setdefault(platform["id"], set())
    if fs_name in used_names:
        dedupe = 2
        while f"{dump_title}{tags} (v{dedupe}).{ext}"[:445] in used_names:
            dedupe += 1
        fs_name = f"{dump_title}{tags} (v{dedupe}).{ext}"[:445]
    used_names.add(fs_name)
    parts = compute_file_name_parts(fs_name)
    multi_disc = rng.random() < 0.08
    size = rng.randint(256 * 1024, 8 * 1024 * 1024 * 1024)
    created = rand_past(rng, now)
    hashable = ext not in ("iso", "cso", "wbfs")

    # Provider presence is sparse and overlapping, like a real scan.
    has_igdb = is_sibling or rng.random() < 0.72
    has_moby = rng.random() < 0.45
    has_ss = rng.random() < 0.55
    has_ra = hashable and rng.random() < 0.30
    has_lb = rng.random() < 0.40
    has_hash = rng.random() < 0.35
    has_hltb = rng.random() < 0.30
    has_fp = platform["slug"] in ("flash", "browser") or rng.random() < 0.05
    igdb_id = (
        seed["igdb_id"]
        if seed and is_sibling
        else (rng.randint(1, 300000) if has_igdb else None)
    )
    if not is_sibling and igdb_id is not None:
        shelf.sibling_seed[platform["id"]] = {"igdb_id": igdb_id, "facts": f}

    # n_shots is drawn even without images, so the image flags never shift the rows.
    n_shots = rng.randint(0, 4)
    media_paths: dict[str, str] = {}
    image_job = None
    image_files = 0
    with_images = args.images and (
        args.image_limit is None or rid - first_rom_id < args.image_limit
    )
    if with_images:
        job = RomImageJob(
            resources_base=args.resources_path,
            seed=args.seed,
            platform_id=platform["id"],
            rom_id=rid,
            fidelity=rom_fidelity(args.image_fidelity, rid, args.image_weighted_every),
            n_screenshots=n_shots,
            with_media=args.image_media and has_ss,
            caption=RomCaption(f["title"], platform["name"], f["region"]),
        )
        seeded = plan_rom_images(job)
        if seeded.large and not args.dry_run:
            image_job = job
        path_cover_s, path_cover_l = seeded.small, seeded.large
        path_screenshots, media_paths = seeded.screenshots, seeded.media_paths
        image_files = seeded.files_written
    else:
        path_cover_s = path_cover_l = ""
        path_screenshots = []

    rom_folder = shelf.games_dir(platform["slug"])
    row = {
        "id": rid,
        "platform_id": platform["id"],
        "igdb_id": igdb_id,
        "moby_id": rng.randint(1, 200000) if has_moby else None,
        "ss_id": rng.randint(1, 200000) if has_ss else None,
        "ra_id": rng.randint(1, 30000) if has_ra else None,
        "launchbox_id": rng.randint(1, 100000) if has_lb else None,
        "hasheous_id": rng.randint(1, 100000) if has_hash else None,
        "hltb_id": rng.randint(1, 100000) if has_hltb else None,
        "sgdb_id": None,
        "tgdb_id": None,
        "flashpoint_id": rand_hex(rng, 8) if has_fp else None,
        "gamelist_id": None,
        "libretro_id": None,
        "fs_name": fs_name,
        "fs_name_no_tags": parts.no_tags,
        "fs_name_no_ext": parts.no_ext,
        "fs_extension": parts.extension,
        "fs_path": rom_folder,
        "full_path_hash": compute_full_path_hash(rom_folder, fs_name),
        "fs_size_bytes": size,
        "name": f["title"],
        "name_sort_key": compute_name_sort_key(f["title"]),
        "slug": f["slug"],
        "summary": f["summary"],
        "igdb_metadata": build_igdb_metadata(rng, f) if has_igdb else {},
        "moby_metadata": build_moby_metadata(rng, f, platform) if has_moby else {},
        "ss_metadata": build_ss_metadata(rng, f) | media_paths if has_ss else {},
        "ra_metadata": build_ra_metadata(rng, f) if has_ra else {},
        "launchbox_metadata": build_launchbox_metadata(rng, f) if has_lb else {},
        "hasheous_metadata": build_hasheous_metadata(rng) if has_hash else {},
        "hltb_metadata": build_hltb_metadata(rng, f) if has_hltb else {},
        "flashpoint_metadata": build_flashpoint_metadata(rng, f) if has_fp else {},
        "gamelist_metadata": {},
        "manual_metadata": {},
        "path_cover_s": path_cover_s,
        "path_cover_l": path_cover_l,
        "url_cover": "",
        "path_manual": "",
        "url_manual": "",
        "path_screenshots": path_screenshots,
        "url_screenshots": [],
        "revision": f["revision"],
        "version": None,
        "regions": [f["region"]],
        "languages": f["languages"],
        "tags": [],
        "crc_hash": rand_hex(rng, 4) if hashable else None,
        "md5_hash": rand_hex(rng, 16) if hashable else None,
        "sha1_hash": rand_hex(rng, 20) if hashable else None,
        "ra_hash": rand_hex(rng, 16) if has_ra else None,
        "missing_from_fs": rng.random() < 0.02,
        "created_at": created,
        "updated_at": created,
    }
    # A Core insert skips the mapper events that fill these on the model.
    row.update(compute_derived_columns(row))

    game = Game(
        id=rid,
        platform=platform,
        facts=f,
        extension=ext,
        fs_name=fs_name,
        multi_disc=multi_disc,
        size=size,
        created=created,
        hashable=hashable,
        has_ra=has_ra,
        folder=rom_folder,
    )
    return NewRom(game, row, image_job, image_files)
