import re
import zipfile
from io import BytesIO
from typing import IO, Any, Final

import httpx2
from defusedxml import ElementTree as ET

from handler.dump_store import DumpWriter
from handler.metadata.mame_machines import (
    MAME_MACHINES_STORE,
    MAME_MACHINES_TABLE,
    parse_machine,
)
from logger.logger import log
from tasks.registry import UPDATE_MAME_LISTXML_SPEC
from tasks.tasks import RemoteFilePullTask
from utils.context import ctx_httpx_client, initialize_context

from . import UpdateStats

# MAME publishes each release, `-listxml` dump included, on GitHub.
LATEST_RELEASE_URL: Final = "https://api.github.com/repos/mamedev/mame/releases/latest"
LISTXML_ASSET: Final = re.compile(r"^mame\d+lx\.zip$")


def import_listxml(source: IO[bytes], writer: DumpWriter) -> int:
    """Write every set of a `-listxml` document; returns how many it wrote."""
    written = 0
    ctx = ET.iterparse(source, events=("start", "end"))
    _, root = next(iter(ctx))
    for event, elem in ctx:
        # Every `<machine>` is a direct child of `<mame>`.
        if event != "end" or elem.tag != "machine":
            continue

        parsed = parse_machine(elem)
        if parsed is not None:
            name, machine = parsed
            writer.put(MAME_MACHINES_TABLE, name, machine)
            written += 1

        # The parsed machines stay attached to the root until cleared.
        root.clear()

    return written


class UpdateMameListxmlTask(RemoteFilePullTask):
    follow_redirects = True

    def __init__(self) -> None:
        super().__init__(UPDATE_MAME_LISTXML_SPEC, url=LATEST_RELEASE_URL)

    async def _listxml_url(self) -> str:
        """The download URL of the latest release's `-listxml` zip."""
        response = await ctx_httpx_client.get().get(LATEST_RELEASE_URL, timeout=30)
        response.raise_for_status()
        release = response.json()
        for asset in release.get("assets", []):
            if LISTXML_ASSET.match(asset.get("name", "")):
                return str(asset["browser_download_url"])

        raise RuntimeError(
            f"MAME release {release.get('tag_name')} has no -listxml download"
        )

    @initialize_context()
    async def run(self) -> dict[str, Any]:
        update_stats = UpdateStats()

        try:
            self.url = await self._listxml_url()
        except (httpx2.HTTPError, ValueError, KeyError) as exc:
            raise RuntimeError(f"Could not find MAME's latest release: {exc}") from exc

        log.info(f"Downloading the MAME machine list from {self.url}")
        content = await super().run()

        with MAME_MACHINES_STORE.build() as writer:
            try:
                with zipfile.ZipFile(BytesIO(content)) as z:
                    xml_files = [n for n in z.namelist() if n.endswith(".xml")]
                    if not xml_files:
                        raise RuntimeError("The archive holds no XML file")

                    with z.open(xml_files[0], "r") as f:
                        written = import_listxml(f, writer)
            except (zipfile.BadZipFile, OSError) as exc:
                raise RuntimeError("Could not read the MAME machine list") from exc

        update_stats.update(processed=written, total=written)
        log.info(f"MAME machine list updated with {written} sets")

        return update_stats.to_dict()


update_mame_listxml_task = UpdateMameListxmlTask()
