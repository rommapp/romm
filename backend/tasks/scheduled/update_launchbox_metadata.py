import sys
import zipfile
from collections.abc import Callable, Iterator
from io import BytesIO
from typing import IO, Any, Final

from defusedxml import ElementTree as ET

from handler.lookup.dump_store import DumpWriter
from handler.metadata import meta_launchbox_handler
from handler.metadata.launchbox_handler.types import (
    LAUNCHBOX_ALTERNATE_NAME_TABLE,
    LAUNCHBOX_FILE_FIELDS,
    LAUNCHBOX_FILES_TABLE,
    LAUNCHBOX_FOLDED_ALTERNATE_NAME_TABLE,
    LAUNCHBOX_FOLDED_NAME_TABLE,
    LAUNCHBOX_IMAGE_FIELDS,
    LAUNCHBOX_IMAGE_TABLE,
    LAUNCHBOX_LONG_VOWEL_NAME_TABLE,
    LAUNCHBOX_MAME_FIELDS,
    LAUNCHBOX_MAME_TABLE,
    LAUNCHBOX_METADATA_STORE,
    LAUNCHBOX_METADATA_TABLE,
    LAUNCHBOX_NAME_TABLE,
)
from handler.metadata.launchbox_handler.utils import (
    fold_long_vowels,
    fold_title,
    has_long_vowel,
    put_unambiguous,
)
from logger.logger import log
from tasks.registry import UPDATE_LAUNCHBOX_METADATA_SPEC
from tasks.tasks import RemoteFilePullTask
from utils.context import initialize_context

from . import UpdateStats


def _element_to_dict(elem: Any, fields: frozenset[str] | None = None) -> dict[str, Any]:
    if fields is None:
        return {child.tag: child.text for child in elem}
    return {child.tag: child.text for child in elem if child.tag in fields}


def _iter_elements(source: Any) -> Iterator[Any]:
    """Yield each top-level record, discarding it once the caller moves on.

    `iterparse` keeps every element it has parsed attached to the root, so
    without dropping them the whole document ends up in memory.
    """
    ctx = ET.iterparse(source, events=("start", "end"))

    try:
        _, root = next(iter(ctx))
    except StopIteration:
        return

    depth = 0
    for event, elem in ctx:
        if event == "start":
            depth += 1
            continue

        depth -= 1
        if depth > 0:
            continue

        yield elem
        root.clear()


def _import_metadata(source: IO[bytes], writer: DumpWriter) -> None:
    current_game_image_db_id: str | None = None
    current_game_images: list[dict[str, Any]] = []
    # Alternate names carry no platform, and the dump lists them after every game.
    platform_by_id: dict[str, str] = {}
    alternates: dict[str, str] = {}
    folded_alternates: dict[str, str] = {}
    long_vowels: dict[str, str] = {}

    for elem in _iter_elements(source):
        if elem.tag == "Game":
            database_id = (elem.findtext("DatabaseID") or "").strip()
            if database_id:
                writer.put(
                    LAUNCHBOX_METADATA_TABLE, database_id, _element_to_dict(elem)
                )

            name = (elem.findtext("Name") or "").strip()
            platform_name = (elem.findtext("Platform") or "").strip()
            if database_id and platform_name:
                platform_by_id[database_id] = sys.intern(platform_name)

            if database_id and name and platform_name:
                # The title indexes hold the id, not a second copy of the record.
                writer.put(
                    LAUNCHBOX_NAME_TABLE,
                    f"{name.lower()}:{platform_name}",
                    database_id,
                )

                folded = fold_title(name)
                if folded:
                    writer.put(
                        LAUNCHBOX_FOLDED_NAME_TABLE,
                        f"{folded}:{platform_name}",
                        database_id,
                    )
                    if has_long_vowel(name):
                        put_unambiguous(
                            long_vowels,
                            f"{fold_long_vowels(name)}:{platform_name}",
                            database_id,
                        )

        elif elem.tag == "GameAlternateName":
            alternate_name = (elem.findtext("AlternateName") or "").strip()
            alternate_id = (elem.findtext("DatabaseID") or "").strip()
            alternate_platform = platform_by_id.get(alternate_id)
            if alternate_name and alternate_platform:
                put_unambiguous(
                    alternates,
                    f"{alternate_name.lower()}:{alternate_platform}",
                    alternate_id,
                )

                folded = fold_title(alternate_name)
                if folded:
                    put_unambiguous(
                        folded_alternates,
                        f"{folded}:{alternate_platform}",
                        alternate_id,
                    )
                    if has_long_vowel(alternate_name):
                        put_unambiguous(
                            long_vowels,
                            f"{fold_long_vowels(alternate_name)}:{alternate_platform}",
                            alternate_id,
                        )

        elif elem.tag == "GameImage":
            image_id = (elem.findtext("DatabaseID") or "").strip()
            if not image_id:
                continue

            # A game's images are contiguous in the dump.
            if (
                current_game_image_db_id is not None
                and image_id != current_game_image_db_id
            ):
                writer.put(
                    LAUNCHBOX_IMAGE_TABLE,
                    current_game_image_db_id,
                    current_game_images,
                )
                current_game_images = []

            current_game_image_db_id = image_id
            current_game_images.append(_element_to_dict(elem, LAUNCHBOX_IMAGE_FIELDS))

    if current_game_image_db_id is not None:
        writer.put(LAUNCHBOX_IMAGE_TABLE, current_game_image_db_id, current_game_images)

    # A shared exact name is left out, so a primary name that folds to it can still
    # match. The folded index marks it as ambiguous after that.
    for key, indexed_id in alternates.items():
        if indexed_id:
            writer.put(LAUNCHBOX_ALTERNATE_NAME_TABLE, key, indexed_id)

    for table, index in (
        (LAUNCHBOX_FOLDED_ALTERNATE_NAME_TABLE, folded_alternates),
        (LAUNCHBOX_LONG_VOWEL_NAME_TABLE, long_vowels),
    ):
        for key, indexed_id in index.items():
            writer.put(table, key, indexed_id)


def _import_mame(source: IO[bytes], writer: DumpWriter) -> None:
    for elem in _iter_elements(source):
        if elem.tag != "MameFile":
            continue

        file_name = (elem.findtext("FileName") or "").strip()
        if file_name:
            writer.put(
                LAUNCHBOX_MAME_TABLE,
                file_name,
                _element_to_dict(elem, LAUNCHBOX_MAME_FIELDS),
            )


def _import_files(source: IO[bytes], writer: DumpWriter) -> None:
    for elem in _iter_elements(source):
        if elem.tag != "File":
            continue

        file_name = (elem.findtext("FileName") or "").strip()
        platform_name = (elem.findtext("Platform") or "").strip()
        if file_name and platform_name:
            # The same dump filename exists on several platforms, so the key
            # has to carry the platform too.
            writer.put(
                LAUNCHBOX_FILES_TABLE,
                f"{file_name.lower()}:{platform_name}",
                _element_to_dict(elem, LAUNCHBOX_FILE_FIELDS),
            )


# Keys are stored the way lookups build them: stripped, and lowercased wherever
# the lookup lowercases.
ARCHIVE_IMPORTERS: Final[dict[str, Callable[[IO[bytes], DumpWriter], None]]] = {
    "Metadata.xml": _import_metadata,
    "Mame.xml": _import_mame,
    "Files.xml": _import_files,
}


class UpdateLaunchboxMetadataTask(RemoteFilePullTask):
    def __init__(self) -> None:
        super().__init__(
            UPDATE_LAUNCHBOX_METADATA_SPEC,
            url="https://gamesdb.launchbox-app.com/Metadata.zip",
        )

    @initialize_context()
    async def run(self) -> dict[str, Any]:
        update_stats = UpdateStats()

        if not meta_launchbox_handler.is_cloud_enabled():
            log.warning("Launchbox API is not enabled, skipping metadata update")
            return update_stats.to_dict()

        content = await super().run()

        # Only archive errors are wrapped; a failure writing the store keeps its own.
        with LAUNCHBOX_METADATA_STORE.build() as writer:
            try:
                with zipfile.ZipFile(BytesIO(content)) as z:
                    file_list = z.namelist()
                    update_stats.update(processed=0, total=len(file_list))

                    for processed_files, file in enumerate(file_list, start=1):
                        importer = ARCHIVE_IMPORTERS.get(file)
                        if importer is not None:
                            with z.open(file, "r") as f:
                                importer(f, writer)

                        update_stats.update(processed=processed_files)

            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise RuntimeError(
                    "Could not read the LaunchBox metadata archive"
                ) from exc

        log.info("Scheduled launchbox metadata update completed!")

        return update_stats.to_dict()


update_launchbox_metadata_task = UpdateLaunchboxMetadataTask()
