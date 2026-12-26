"""Which releases exist, which engines each supported, and which share migrations."""

import hashlib
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from tools.upgrade_matrix.proc import CommandFailed, run

REPO = Path(__file__).resolve().parents[3]
ENGINES = ("mariadb", "mysql", "postgresql")
VERSIONS_DIR = "backend/alembic/versions"
# Where a release may read `ROMM_DB_DRIVER` to build its connection URL.
DRIVER_SOURCES = (
    "backend/config/config_manager.py",
    "backend/config/__init__.py",
    "backend/utils/database.py",
)
IMAGE_REPOSITORIES = (
    "docker.io/rommapp/romm",
    "docker.io/zurdi15/romm",
    "ghcr.io/rommapp/romm",
)


@dataclass(frozen=True)
class Release:
    tag: str
    engines: tuple[str, ...]
    # Releases with the same digest ran byte-identical migration files.
    migrations: str

    @property
    def seed(self) -> int:
        return int(hashlib.sha256(self.tag.encode()).hexdigest()[:8], 16)


def git(*args: str) -> str:
    return run(["git", "-C", str(REPO), *args])


def _show(tag: str, path: str) -> str:
    try:
        return git("show", f"{tag}:{path}")
    except CommandFailed:
        return ""


def _engines(tag: str) -> tuple[str, ...]:
    code = "\n".join(_show(tag, path) for path in DRIVER_SOURCES)
    return tuple(e for e in ENGINES if re.search(rf'ROMM_DB_DRIVER == "{e}"', code))


@cache
def all_releases() -> tuple[Release, ...]:
    tags = [
        tag
        for tag in git("tag", "--sort=version:refname").split()
        if re.fullmatch(r"[3-5]\.\d+\.\d+", tag)
    ]
    return tuple(
        Release(
            tag=tag,
            engines=_engines(tag),
            migrations=hashlib.sha256(
                git("ls-tree", "-r", f"{tag}:{VERSIONS_DIR}").encode()
            ).hexdigest()[:12],
        )
        for tag in tags
    )


def select(tags: str | None) -> list[Release]:
    """The releases named in a comma-separated list, or all of them."""
    releases = all_releases()
    if not tags:
        return list(releases)
    known = {release.tag: release for release in releases}
    missing = [tag for tag in tags.split(",") if tag not in known]
    if missing:
        raise SystemExit(f"Unknown releases: {', '.join(missing)}")
    return [known[tag] for tag in tags.split(",")]
