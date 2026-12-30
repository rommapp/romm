"""Compare the GOG matches of this checkout and another revision for a file list."""

# Usage (from backend/): PYTHONPATH=. uv run python tools/compare_gog_matching.py \
#     <file list> [baseline revision, default origin/master]
# The list holds one path per line, relative to the platform folder, such as the
# output of `find . -type f`. Each top-level folder or file is one ROM.
import asyncio
import os
import subprocess  # nosec B404
import sys
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath
from types import ModuleType
from unittest.mock import MagicMock

os.environ["GOG_API_ENABLED"] = "true"
# Importing the handlers needs these, though nothing connects to the database.
os.environ.setdefault("ROMM_AUTH_SECRET_KEY", "offline")
os.environ.setdefault("ROMM_BASE_PATH", tempfile.gettempdir())
os.environ.setdefault("DB_USER", "offline")
os.environ.setdefault("DB_PASSWD", "offline")

from adapters.services.gog import GogService  # noqa: E402
from adapters.services.gog_types import GogCatalogProduct  # noqa: E402
from handler.metadata import gog_handler  # noqa: E402
from models.rom import Rom, RomFile  # noqa: E402
from utils.context import initialize_context  # noqa: E402

HANDLER_PATH = "backend/handler/metadata/gog_handler.py"
MAX_CONCURRENT_SEARCHES = 4


class CachedSearch(GogService):
    """A store search that runs once per term and shares its results between revisions."""

    def __init__(self) -> None:
        super().__init__()
        self._limit = asyncio.Semaphore(MAX_CONCURRENT_SEARCHES)
        self._searches: dict[str, asyncio.Task[list[GogCatalogProduct]]] = {}
        self.titles: dict[int, str] = {}

    async def _search(self, term: str) -> list[GogCatalogProduct]:
        async with self._limit:
            products = await super().search_products(term)
        self.titles.update({int(p["id"]): p["title"] for p in products})
        return products

    async def search_products(
        self, term: str, *, limit: int = 20
    ) -> list[GogCatalogProduct]:
        if term not in self._searches:
            self._searches[term] = asyncio.create_task(self._search(term))
        return await self._searches[term]


def load_revision(revision: str) -> ModuleType:
    source = subprocess.run(  # nosec B603 B607
        ["git", "show", f"{revision}:{HANDLER_PATH}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    # A name inside the package lets the handler's relative imports resolve.
    module = ModuleType("handler.metadata.baseline_gog_handler")
    module.__package__ = "handler.metadata"
    sys.modules[module.__name__] = module
    exec(
        compile(source, f"{revision}:{HANDLER_PATH}", "exec"), module.__dict__
    )  # nosec B102
    return module


def read_roms(file_list: Path) -> dict[str, list[RomFile]]:
    roms: dict[str, list[RomFile]] = defaultdict(list)
    for line in file_list.read_text().splitlines():
        path = PurePosixPath(line.strip())
        if path.parts:
            roms[path.parts[0]].append(
                RomFile(file_name=path.name, file_path=str(path.parent))
            )
    return roms


def matcher(module: ModuleType, service: CachedSearch) -> gog_handler.GogHandler:
    handler: gog_handler.GogHandler = module.GogHandler()
    handler.gog_service = service

    async def matched_id(_rom: Rom | None, gog_id: int) -> gog_handler.GogRom:
        return gog_handler.GogRom(gog_id=gog_id)

    # Only the IDs are compared, so the product is not fetched.
    handler.get_rom_by_id = matched_id  # type: ignore[assignment, method-assign]
    return handler


async def main(file_list: Path, revision: str) -> None:
    roms = read_roms(file_list)
    async with initialize_context():
        service = CachedSearch()
        baseline = matcher(load_revision(revision), service)
        current = matcher(gog_handler, service)

        async def match(name: str) -> tuple[str, int | None, int | None]:
            rom = MagicMock(spec=Rom)
            before = await baseline.get_rom(rom, name, roms[name])
            after = await current.get_rom(rom, name, roms[name])
            return name, before["gog_id"], after["gog_id"]

        results = await asyncio.gather(*map(match, sorted(roms)))

    def title(gog_id: int | None) -> str:
        return service.titles.get(gog_id, str(gog_id)) if gog_id else "-"

    print("rom\tbaseline\tcurrent")
    for name, before, after in results:
        marker = "" if before == after else "\t<- changed"
        print(f"{name}\t{title(before)}\t{title(after)}{marker}")
    total = len(results)
    print(f"\n{revision}: {sum(b is not None for _, b, _ in results)} of {total}")
    print(f"this checkout: {sum(a is not None for _, _, a in results)} of {total}")


if __name__ == "__main__":
    asyncio.run(
        main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "origin/master")
    )
