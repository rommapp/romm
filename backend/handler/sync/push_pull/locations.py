"""Where a push-pull device keeps one platform's saves, and how to read them."""

from __future__ import annotations

import os
from dataclasses import dataclass

from handler.sync.push_pull.config import SaveUnit
from handler.sync.push_pull.remote import RemoteEntry, RemoteFs
from models.assets import SAVE_SLOT_MAX_LENGTH, SaveLineage
from models.platform import Platform
from models.rom import Rom

# Neither passes `SaveLocation.holds`, so no sync takes them for a save.
STAGING_SUFFIX = ".ROMMNEW"
RETIRED_SUFFIX = ".ROMMOLD"

FOLDER_EXTENSION = "zip"


def is_safe_name(name: str) -> bool:
    """Whether `name` is one plain file or folder name, never a path."""
    return (
        bool(name)
        and name not in (".", "..")
        and not any(c in name for c in "/\\\x00")
        and len(name.encode()) <= SAVE_SLOT_MAX_LENGTH
    )


class RomIndex:
    """A platform's ROMs, by the file name their saves carry."""

    def __init__(self, roms: list[Rom]) -> None:
        self._by_name: dict[str, Rom] = {}
        for rom in roms:
            if rom.fs_name_no_ext:
                self._by_name.setdefault(rom.fs_name_no_ext.casefold(), rom)

    def by_name(self, name: str | None) -> Rom | None:
        return self._by_name.get(name.casefold()) if name else None


@dataclass
class SaveLocation:
    """One directory of a device: each entry of it is a save, kept in a slot of its name.

    Subclass it for devices whose saves need more than a name to find their ROM.
    """

    platform: Platform
    path: str
    unit: SaveUnit = "file"
    extension: str | None = None
    emulator: str | None = None
    # A portable save loads on any device; one that is not, such as a console's
    # signed save, only goes back to the device it came from.
    portable: bool = True
    max_bytes: int = 256 * 1024 * 1024
    max_files: int = 128

    def unit_path(self, name: str) -> str:
        return f"{self.path}/{name}"

    def holds(self, entry: RemoteEntry) -> bool:
        """Whether a directory entry is a save of this location."""
        if entry.is_dir != (self.unit == "folder") or not is_safe_name(entry.name):
            return False
        if entry.name.endswith((STAGING_SUFFIX, RETIRED_SUFFIX)):
            return False
        if self.unit == "file" and self.extension:
            return entry.name.lower().endswith(self.extension)
        return True

    def lineage(self, slot: str) -> SaveLineage:
        """The lineage a slot's versions are kept and pruned in."""
        if self.unit == "folder":
            return SaveLineage(self.emulator, FOLDER_EXTENSION)
        return SaveLineage.of(self.emulator, slot)

    def version_name(self, slot: str) -> str:
        """The file name a new version of the slot is stored under, before its tag."""
        return f"{slot}.{FOLDER_EXTENSION}" if self.unit == "folder" else slot

    def is_complete(self, names: set[str]) -> bool:
        """Whether a folder's files make up a whole save, not one half written."""
        return True

    async def match_rom(
        self, remote: RemoteFs, name: str, names: set[str], roms: RomIndex
    ) -> Rom | None:
        """The ROM a save belongs to, given its name and, for a folder, its files."""
        if self.unit == "folder":
            return roms.by_name(name)
        return roms.by_name(os.path.splitext(name)[0])
