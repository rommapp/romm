"""Builds, for each release and engine, a dump of a database that release really made."""

import hashlib
import json
import re
import shutil
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from tools.upgrade_matrix.fill import Filler
from tools.upgrade_matrix.images import ReleaseImage
from tools.upgrade_matrix.proc import CommandFailed
from tools.upgrade_matrix.releases import Release, all_releases
from tools.upgrade_matrix.servers import (
    FIXTURE_IMAGES,
    MYSQL_FAMILY,
    Server,
    ServerSpec,
    start_redis,
)

DUMP = "dump.sql.gz"
FILES = "romm.tar.gz"
MANIFEST = "manifest.json"
_print_lock = threading.Lock()


def say(message: str) -> None:
    with _print_lock:
        print(message, flush=True)


@dataclass(frozen=True)
class Options:
    root: Path
    work: Path
    roms: int
    charset: str | None
    collation: str | None
    force: bool
    via: str | None = None

    def folder(self, engine: str, tag: str) -> Path:
        name = variant(engine, self.charset, self.collation, self.via)
        return fixture_dir(self.root, name, tag)


def variant(
    engine: str, charset: str | None, collation: str | None, via: str | None = None
) -> str:
    """The fixture folder of an engine, for one kind of database history."""
    parts = (engine, charset, collation, via and "via-" + via.replace(",", "-"))
    return "+".join(part for part in parts if part)


def database_name(*parts: str) -> str:
    name = "um_" + re.sub(r"\W", "_", "_".join(parts))
    if len(name) <= 63:
        return name
    # PostgreSQL cuts a longer name, which would make two databases one.
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    return f"{name[:54]}_{digest}"


def fixture_dir(root: Path, engine_variant: str, tag: str) -> Path:
    return root / engine_variant / tag


def _pack(source: Path, target: Path) -> None:
    with tarfile.open(target, "w:gz", compresslevel=3) as archive:
        for name in ("assets", "resources", "config"):
            (source / name).mkdir(exist_ok=True)
            archive.add(source / name, arcname=name)


def _fill(server: Server, release: Release, schema: Path, options: Options) -> None:
    engine = server.spec.engine
    name = variant(engine, options.charset, options.collation)
    target = options.folder(engine, release.tag)
    database = database_name("fill", name, release.tag)
    romm = options.work / database
    shutil.rmtree(romm, ignore_errors=True)
    romm.mkdir(parents=True)
    server.create_database(database, options.charset, options.collation)
    try:
        server.restore(database, schema)
        sql_engine = server.engine(database)
        charset = options.charset or "utf8mb4"
        filler = Filler(sql_engine, romm, release.seed, options.roms, charset)
        report = filler.run()
        target.mkdir(parents=True, exist_ok=True)
        server.dump(database, target / DUMP)
        _pack(romm, target / FILES)
        manifest = {
            "release": release.tag,
            "engine": engine,
            "server": server.spec.image,
            "charset": options.charset,
            "collation": options.collation,
            "migrations": release.migrations,
            "seed": release.seed,
            **report,
        }
        (target / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        say(f"built {name}/{release.tag}: {report['rows'].get('roms')} roms")
    finally:
        server.drop_database(database)
        shutil.rmtree(romm, ignore_errors=True)


def _upgrade_from(
    server: Server, steps: list[str], release: Release, base: Path, options: Options
) -> None:
    """Have releases upgrade an older fixture in turn, and keep whatever they leave.

    A release whose migrations fail on an engine leaves the database half
    upgraded there, which is then the only state such an install can be in.
    """
    engine = server.spec.engine
    target = options.folder(engine, release.tag)
    database = database_name("via", target.parent.name, release.tag)
    romm = options.work / database
    shutil.rmtree(romm, ignore_errors=True)
    romm.mkdir(parents=True)
    try:
        server.create_database(database, options.charset, options.collation)
        server.restore(database, base / DUMP)
        with tarfile.open(base / FILES) as archive:
            archive.extractall(romm, filter="data")
        error = None
        try:
            for tag in steps:
                with ReleaseImage(tag) as image:
                    image.migrate(server, database, romm)
        except CommandFailed as exc:
            error = f"{tag}: {exc}"
        target.mkdir(parents=True, exist_ok=True)
        server.dump(database, target / DUMP)
        _pack(romm, target / FILES)
        manifest = json.loads((base / MANIFEST).read_text())
        manifest |= {
            "release": release.tag,
            "migrations": release.migrations,
            "upgraded_from": manifest["release"],
            "upgraded_by": steps,
            "own_migrations_failed": error,
        }
        (target / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        outcome = "stopped halfway" if error else "completed"
        say(f"built {target.parent.name}/{release.tag} from {base.name}, {outcome}")
    finally:
        server.drop_database(database)
        shutil.rmtree(romm, ignore_errors=True)


def _build_upgraded(
    servers: dict[str, Server], releases: list[Release], options: Options
) -> None:
    """Fixtures for the releases that could not install on an empty database."""
    for release in releases:
        for engine, server in servers.items():
            if engine not in release.engines:
                continue
            if (options.folder(engine, release.tag) / MANIFEST).exists():
                continue
            order = [other.tag for other in all_releases()]
            older = order[: order.index(release.tag)]
            steps = [release.tag]
            if options.via:
                # The first release installs; the later ones upgrade it on the way.
                first, *rest = options.via.split(",")
                steps = [tag for tag in rest if tag in older] + steps
                plain = variant(engine, options.charset, options.collation)
                bases = [fixture_dir(options.root, plain, first)]
            else:
                bases = [options.folder(engine, tag) for tag in reversed(older)]
            base = next((b for b in bases if _installed_cleanly(b)), None)
            if base is None:
                say(f"no older {engine} fixture to bring to {release.tag}")
                continue
            _upgrade_from(server, steps, release, base, options)


def _installed_cleanly(folder: Path) -> bool:
    path = folder / MANIFEST
    return path.exists() and not json.loads(path.read_text()).get(
        "own_migrations_failed"
    )


def _build_group(
    servers: dict[str, Server], releases: list[Release], options: Options
) -> list[str]:
    """Run one real image for releases with identical migrations, then fill each apart."""
    first = releases[0]
    failures: list[str] = []
    with ReleaseImage(first.tag) as image:
        if differing := image.differing_migrations():
            raise RuntimeError(f"{image.reference} differs from its tag: {differing}")
        for engine, server in servers.items():
            if engine not in first.engines or all(
                (options.folder(engine, release.tag) / MANIFEST).exists()
                for release in releases
            ):
                continue
            name = options.folder(engine, first.tag).parent.name
            schema_database = database_name("schema", name, first.tag)
            work = options.work / schema_database
            # 4.1 and 4.2 refuse to start without the file.
            (work / "config").mkdir(parents=True, exist_ok=True)
            (work / "config" / "config.yml").touch()
            schema = work / DUMP
            try:
                server.create_database(
                    schema_database, options.charset, options.collation
                )
                image.migrate(server, schema_database, work)
                server.dump(schema_database, schema)
                for release in releases:
                    if not (options.folder(engine, release.tag) / MANIFEST).exists():
                        _fill(server, release, schema, options)
            except Exception as exc:
                message = f"{name}/{first.tag}: {type(exc).__name__}: {str(exc)[:1500]}"
                say(f"FAILED {message}")
                failures.append(message)
            finally:
                server.drop_database(schema_database)
                shutil.rmtree(work, ignore_errors=True)
    return failures


def build(
    releases: list[Release], engines: list[str], options: Options, jobs: int
) -> list[str]:
    started = time.monotonic()
    if options.charset or options.collation:
        engines = [engine for engine in engines if engine in MYSQL_FAMILY]
    start_redis()
    servers = {}
    for engine in engines:
        servers[engine] = Server(ServerSpec(engine, FIXTURE_IMAGES[engine]))
        servers[engine].start()
    if options.force:
        for release in releases:
            for engine in engines:
                shutil.rmtree(options.folder(engine, release.tag), ignore_errors=True)
    wanted = [
        release
        for release in releases
        if any(
            not (options.folder(engine, release.tag) / MANIFEST).exists()
            for engine in servers
            if engine in release.engines
        )
    ]
    if options.via:
        _build_upgraded(servers, wanted, options)
        return []
    groups = [
        list(group)
        for _, group in groupby(
            sorted(wanted, key=lambda r: r.migrations), key=lambda r: r.migrations
        )
    ]
    with ThreadPoolExecutor(jobs) as pool:
        results = pool.map(lambda group: _build_group(servers, group, options), groups)
        failures = [failure for result in results for failure in result]
    _build_upgraded(servers, wanted, options)
    say(
        f"{len(wanted)} releases in {time.monotonic() - started:.0f}s, {len(failures)} failures"
    )
    return failures
