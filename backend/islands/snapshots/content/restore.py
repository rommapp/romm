"""A stored save restored as the files one emulator core reads, through sigil."""

import asyncio
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from adapters.services.sigil import (
    NATIVE_SAVE_PLATFORM_SLUGS,
    SIGIL_RESTORE_PLATFORM_SLUGS,
    SigilGame,
    SigilService,
    sigil_binding,
)
from adapters.services.sigil_restore import (
    RefusalCode,
    RestoreCompanion,
    RestoredFiles,
    RestoreTarget,
    SaveRestoreError,
    SigilRefusal,
    check_restore,
    merge_into_container,
    restore_layouts,
    restore_per_game,
)
from handler.database import db_rom_handler
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.slots import sync_file
from models.assets import Save, SaveShape
from models.rom import Rom, RomFile
from utils.disc_sets import loaded_file

# Units that travel as an archive, which no core reads as its save file.
_ARCHIVED_SHAPES: Final = frozenset({SaveShape.MULTI, SaveShape.FOLDER})

_GOPHER64: Final = "gopher64"
# Gopher64 names a save after the ROM's SHA-256.
_GOPHER64_NAME: Final = re.compile(r"-[0-9A-F]{64}(?![0-9A-F])")
# Sigil's names for the saves Gopher64 keeps in the N64's own byte order.
_BUS_ORDER_NAMES: Final = {".sra": "sram", ".fla": "flash"}


class NotConvertible(ValueError):
    """A save or platform no core conversion applies to."""


class NativeUnitRejected(ValueError):
    """A unit labelled native that the core it names can't read."""


class ConversionUnavailable(RuntimeError):
    """This server lacks the sigil binding a conversion needs."""

    def __init__(self) -> None:
        super().__init__("Save conversion needs sigil, which this server lacks")


def restore_platform(platform_slug: str) -> str:
    """Sigil's slug for a RomM platform whose saves it restores.

    Raises:
        NotConvertible: sigil restores no saves for the platform.
    """
    sigil_platform = SIGIL_RESTORE_PLATFORM_SLUGS.get(platform_slug)
    if sigil_platform is None:
        raise NotConvertible(f"Saves for {platform_slug} can't be converted for a core")
    return sigil_platform


def convertible_rom(save: Save) -> Rom | None:
    """The save's ROM when a core needs it converted, or None when it serves as stored.

    Raises:
        NotConvertible: the save has no ROM, or is an archived unit on a
            platform sigil can't convert.
    """
    rom = save.rom
    if rom is None:
        raise NotConvertible(f"Save {save.id} has no ROM to convert it for")
    if rom.platform_slug not in NATIVE_SAVE_PLATFORM_SLUGS:
        return rom
    if save.shape in _ARCHIVED_SHAPES:
        raise NotConvertible(
            f"A {save.shape} save for {rom.platform_slug} can't be "
            "converted for a core"
        )
    return None


def _stored_game(
    rom: Rom, rom_file: RomFile | None = None
) -> tuple[SigilGame, list[RomFile]]:
    """The game as `rom_file` identifies it, or else the file the ROM's channels key to."""
    restore_platform(rom.platform_slug)
    rom_files = db_rom_handler.rom_files_for_rom_id(rom.id)
    game = SigilService.stored_game(rom, rom_files, rom_file or sync_file(rom_files))
    if game is None:
        raise ConversionUnavailable()
    return game, rom_files


def _content_file_name(
    rom: Rom, rom_file: RomFile | None, rom_files: Sequence[RomFile]
) -> str:
    """The name of the file an emulator loads for `rom_file`, or else for the file
    the ROM's channels key to."""
    content_file = rom_file or sync_file(rom_files)
    if content_file is None:
        return rom.fs_name
    return loaded_file(content_file, rom_files).file_name


def _channel_file(save: Save) -> RomFile | None:
    channel = (
        db_snapshot_handler.get_channel(save.channel_id) if save.channel_id else None
    )
    return db_snapshot_handler.get_channel_file(channel) if channel else None


def _unit_name(save: Save) -> str:
    """The name that tells sigil the save's byte order. Sigil reads any `.sra` or
    `.fla` as word-swapped, which Gopher64's own files aren't."""
    name = _BUS_ORDER_NAMES.get(Path(save.file_name).suffix.lower())
    if name and (
        _GOPHER64 in (save.emulator, save.core) or _GOPHER64_NAME.search(save.file_name)
    ):
        return name
    return save.file_name


def _companions(companions: Sequence[Save]) -> list[RestoreCompanion]:
    restored: list[RestoreCompanion] = []
    for save in companions:
        if save.rom is None:
            raise NotConvertible(f"Companion save {save.id} has no ROM")
        game, _ = _stored_game(save.rom)
        restored.append(RestoreCompanion(game_ids=game.game_ids))
    return restored


async def check_native_unit(
    rom: Rom, rom_file: RomFile | None, core: str, unit: bytes, unit_name: str
) -> None:
    """Refuse a one-file native unit whose bytes sigil can't read as `core`'s save.

    Raises:
        NativeUnitRejected: with the reason a client can show.
    """
    if rom.platform_slug in NATIVE_SAVE_PLATFORM_SLUGS:
        return
    try:
        game, rom_files = _stored_game(rom)
    except NotConvertible, ConversionUnavailable:
        return
    try:
        layouts = restore_layouts(game.result.platform)
    except SaveRestoreError:
        return
    except sigil_binding().SigilError:
        return
    if core not in {row.id for row in layouts}:
        return
    target = RestoreTarget(
        core=core,
        options={},
        profile=None,
        content_path=_content_file_name(rom, rom_file, rom_files),
        unit_name=unit_name,
    )
    try:
        await check_restore(unit, game, target)
    except SaveRestoreError as exc:
        if isinstance(exc, SigilRefusal) and exc.code is RefusalCode.UNSUPPORTED_FORMAT:
            raise NativeUnitRejected(
                f"{exc.problem or unit_name} isn't a {core} save: {exc}"
            ) from exc


async def restore_for_core(
    save: Save,
    rom: Rom,
    file_path: Path,
    *,
    core: str,
    options: Mapping[str, str],
    profile: str | None,
    companions: Sequence[Save],
    container: tuple[str, bytes] | None = None,
) -> RestoredFiles:
    """The save at `file_path` restored for `core`.

    Args:
        companions: each companion save the caller may read.
        container: the client's own card or volume to merge into, by its path
            under the save root. If left out, the restore fills an empty save root.

    Raises:
        NotConvertible: sigil restores no saves for a game's platform.
        ConversionUnavailable: the sigil binding is absent.
        SaveRestoreError: sigil refused the restore.
    """
    channel_file = _channel_file(save)
    game, rom_files = _stored_game(rom, channel_file)
    restored_companions = _companions(companions)
    target = RestoreTarget(
        core=core,
        options=options,
        profile=profile,
        content_path=_content_file_name(rom, channel_file, rom_files),
        unit_name=_unit_name(save),
    )
    unit = await asyncio.to_thread(file_path.read_bytes)
    if container is None:
        return await restore_per_game(unit, game, target, restored_companions)
    container_path, content = container
    return await merge_into_container(
        unit, game, target, container_path, content, restored_companions
    )
