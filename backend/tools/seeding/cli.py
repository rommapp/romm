import argparse
import os
import sys
from typing import NoReturn

from tools.seeding.problems import DOCS, message

from config import ASSETS_BASE_PATH, LIBRARY_BASE_PATH, RESOURCES_BASE_PATH

COMMAND = "uv run tools/generate_test_data.py"
DESCRIPTION = """Fill a RomM database with a made-up library to test against.
Run it from backend/. It writes to the database and folders your .env names,
so point them at something you can throw away."""
EXAMPLES = f"""Examples:
  A small library to click around in
    {COMMAND} --roms 2000 --wipe

  Covers in real shapes and sizes, to check the gallery layout
    {COMMAND} --roms 2000 --image-fidelity 2 --wipe

  Database rows only, with nothing written to disk
    {COMMAND} --roms 2000 --no-images --no-files

  Keep every file in a scratch folder
    {COMMAND} --roms 500 --wipe --resources-path /tmp/seed/resources \\
      --assets-path /tmp/seed/assets --library-path /tmp/seed/library

  See what would be seeded without writing anything
    {COMMAND} --dry-run --roms 2000

Docs: {DOCS}"""


class Parser(argparse.ArgumentParser):
    def error(self, problem: str) -> NoReturn:
        fix = f"Run '{COMMAND} --help' to see the flags and examples"
        sys.stderr.write(message("bad-option", problem, fix) + "\n")
        raise SystemExit(2)


def build_parser() -> Parser:
    parser = Parser(
        usage=f"{COMMAND} [flags]",
        description=DESCRIPTION,
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )

    size = parser.add_argument_group("How much to seed")
    size.add_argument(
        "--roms", type=int, default=2000, help="Games, at least 10 (default: 2000)"
    )
    size.add_argument(
        "--platforms", type=int, default=40, help="Platforms (default: 40)"
    )
    size.add_argument("--users", type=int, default=12, help="Users (default: 12)")
    size.add_argument(
        "--collections", type=int, default=40, help="User collections (default: 40)"
    )
    size.add_argument(
        "--play-sessions",
        type=int,
        default=1000,
        help="Play sessions (default: 1000)",
    )
    size.add_argument(
        "--regular-sessions",
        type=int,
        default=500,
        help="Play sessions of the regular persona, over 5 years (default: 500)",
    )
    size.add_argument(
        "--soundtrack-share",
        type=float,
        default=0.08,
        help="Share of games with a soundtrack, from 0 to 1 (default: 0.08)",
    )
    size.add_argument(
        "--tracks-per-soundtrack",
        type=int,
        default=12,
        help="Most tracks in one soundtrack, at least 3 (default: 12)",
    )

    disk = parser.add_argument_group("Files on disk")
    disk.add_argument(
        "--files",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Labelled stub saves, states and games (default: on)",
    )
    disk.add_argument(
        "--assets-path",
        default=ASSETS_BASE_PATH,
        help=f"Folder for saves and states (default: {ASSETS_BASE_PATH})",
    )
    disk.add_argument(
        "--library-path",
        default=LIBRARY_BASE_PATH,
        help=f"Folder for stub game files (default: {LIBRARY_BASE_PATH})",
    )
    disk.add_argument(
        "--resources-path",
        default=RESOURCES_BASE_PATH,
        help=f"Folder for cover art (default: {RESOURCES_BASE_PATH})",
    )

    art = parser.add_argument_group("Cover art")
    art.add_argument(
        "--images",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Covers, screenshots and media (default: on)",
    )
    art.add_argument(
        "--image-fidelity",
        type=int,
        choices=(1, 2, 3),
        default=1,
        help=(
            "1 one-size mosaics, 2 real mix of cover shapes, 3 real file weights "
            "(default: 1)"
        ),
    )
    art.add_argument(
        "--image-limit",
        type=int,
        default=None,
        help="Draw art for the first N games only (default: all)",
    )
    art.add_argument(
        "--image-weighted-every",
        type=int,
        default=10,
        help="At fidelity 2, give every Nth game real file weights, 0 for none "
        "(default: 10)",
    )
    art.add_argument(
        "--image-media",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="ScreenScraper media such as box3d and fanart (default: off)",
    )
    art.add_argument(
        "--image-workers",
        type=int,
        default=os.cpu_count() or 1,
        help="Processes drawing art (default: all cores)",
    )

    run = parser.add_argument_group("This run")
    run.add_argument(
        "--wipe",
        action="store_true",
        help="EMPTY the seeded tables first. Without it, rows are added",
    )
    run.add_argument(
        "--dry-run", action="store_true", help="Build everything, write nothing"
    )
    run.add_argument(
        "--check",
        action="store_true",
        help="Say whether the last seed finished, and write nothing",
    )
    run.add_argument(
        "--seed",
        type=int,
        default=1337,
        help="The same number makes the same library (default: 1337)",
    )
    run.add_argument(
        "--password",
        default="password",
        help="Password of every seeded user (default: password)",
    )
    run.add_argument(
        "--batch-size",
        type=int,
        default=2000,
        help="Games written per transaction (default: 2000)",
    )
    return parser


def parse_args() -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args()
    least = {
        "roms": 10,
        "platforms": 1,
        "users": 1,
        "collections": 0,
        "play_sessions": 0,
        "regular_sessions": 0,
        "tracks_per_soundtrack": 3,
        "batch_size": 1,
        "image_limit": 0,
    }
    for name, floor in least.items():
        value = getattr(args, name)
        if value is not None and value < floor:
            flag = "--" + name.replace("_", "-")
            parser.error(f"{flag} must be at least {floor}, and it is {value}")
    if not 0 <= args.soundtrack_share <= 1:
        parser.error(
            f"--soundtrack-share must be from 0 to 1, and it is {args.soundtrack_share}"
        )
    return args
