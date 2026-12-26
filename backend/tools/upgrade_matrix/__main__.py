"""Command line: `uv run python -m tools.upgrade_matrix --help` from backend/."""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from tools.upgrade_matrix import fixtures, matrix
from tools.upgrade_matrix.releases import ENGINES, all_releases, select
from tools.upgrade_matrix.servers import (
    FIXTURE_IMAGES,
    MYSQL_FAMILY,
    Server,
    ServerSpec,
    stop_all,
)

IMAGE_ENGINES = {"mariadb": "mariadb", "mysql": "mysql", "postgres": "postgresql"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.upgrade_matrix")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("releases", help="list the releases and their engines")
    commands.add_parser("down", help="remove this tool's database containers")

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--fixtures", type=Path, required=True)
    shared.add_argument("--work", type=Path, help="scratch folder, beside the fixtures")
    shared.add_argument("--releases", help="comma-separated, all by default")
    shared.add_argument("--engines", default=",".join(ENGINES))
    shared.add_argument("--charset", help="character set of the old database")
    shared.add_argument("--collation", help="collation of the old database")
    shared.add_argument(
        "--via",
        help="comma-separated: installed as the first, upgraded in turn by the images of the rest",
    )
    shared.add_argument("--jobs", type=int, default=3)

    build = commands.add_parser("build", parents=[shared], help="make the fixtures")
    build.add_argument("--roms", type=int, default=300)
    build.add_argument("--force", action="store_true", help="rebuild existing ones")

    check = commands.add_parser("run", parents=[shared], help="upgrade the fixtures")
    check.add_argument(
        "--checkout", type=Path, required=True, help="the code under test"
    )
    check.add_argument("--command", dest="upgrade", default=matrix.DEFAULT_COMMAND)
    check.add_argument("--out", type=Path, required=True, help="JSON to write")
    check.add_argument(
        "--server",
        action="append",
        default=[],
        help="image to upgrade on, e.g. mariadb:13.1.2; repeatable",
    )
    check.add_argument("--server-charset", help="the upgrading server's own default")
    check.add_argument("--server-collation", help="the upgrading server's own default")
    check.add_argument(
        "--stock-binlog", action="store_true", help="keep binary logging as shipped"
    )
    check.add_argument("--timeout", type=float, default=1800)
    check.add_argument(
        "--schema-drift", action="store_true", help="also run `alembic check`"
    )
    check.add_argument(
        "--keep", action="store_true", help="leave databases and files behind"
    )

    show = commands.add_parser("table", help="print a results file as a table")
    show.add_argument("results", type=Path, nargs="+")
    return parser


def _run(args: argparse.Namespace, work: Path) -> int:
    images = dict(FIXTURE_IMAGES)
    engines = args.engines.split(",")
    specs = [
        ServerSpec(
            engine,
            image,
            args.server_charset if engine in MYSQL_FAMILY else None,
            args.server_collation if engine in MYSQL_FAMILY else None,
            args.stock_binlog,
        )
        for engine in engines
        for image in (
            [i for i in args.server if IMAGE_ENGINES[i.split(":")[0]] == engine]
            or ([] if args.server else [images[engine]])
        )
    ]
    checkout = args.checkout.resolve()
    target = matrix.Target(
        checkout=checkout,
        command=args.upgrade,
        head=matrix.checkout_head(checkout),
        label=args.out.stem,
        logs=args.out.resolve().parent / f"{args.out.stem}-logs",
        work=work,
        fixtures=args.fixtures.resolve(),
        timeout=args.timeout,
        schema_drift=args.schema_drift,
    )
    options = {
        "fixture_charset": args.charset,
        "fixture_collation": args.collation,
        "via": args.via,
        "charset": args.charset,
        "collation": args.collation,
        "server_charset": args.server_charset,
        "server_collation": args.server_collation,
        "keep": args.keep,
    }
    servers = [Server(spec) for spec in specs]
    cells = matrix.run_matrix(
        target, servers, select(args.releases), options, args.jobs
    )
    matrix.save(args.out, target, cells, options)
    print(matrix.table([asdict(cell) for cell in cells]))
    return any(cell.status != "pass" for cell in cells)


def main() -> int:
    args = _parser().parse_args()
    if args.command == "releases":
        for release in all_releases():
            print(release.tag, release.migrations, ",".join(release.engines))
        return 0
    if args.command == "down":
        stop_all()
        return 0
    if args.command == "table":
        cells = [
            c for path in args.results for c in json.loads(path.read_text())["cells"]
        ]
        print(matrix.table(cells))
        return 0
    work = args.work or args.fixtures.resolve().parent / "matrix-work"
    if args.command == "build":
        options = fixtures.Options(
            root=args.fixtures.resolve(),
            work=work,
            roms=args.roms,
            charset=args.charset,
            collation=args.collation,
            force=args.force,
            via=args.via,
        )
        engines = args.engines.split(",")
        return bool(fixtures.build(select(args.releases), engines, options, args.jobs))
    if args.command == "run":
        return _run(args, work)
    return 1


if __name__ == "__main__":
    sys.exit(main())
