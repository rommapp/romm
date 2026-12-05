import uuid
from dataclasses import dataclass
from typing import Final, Self

from models.channel import Channel
from models.rom import Rom, RomFile

# No file has this size, so a physical game's key never matches a real file's.
PHYSICAL_KEY_SIZE: Final = -1


@dataclass(frozen=True)
class FileKey:
    """The ROM file a channel belongs to: its SHA-1, or its name and size when unhashed."""

    sha1: str | None
    name: str
    size: int

    @classmethod
    def of_file(cls, rom_file: RomFile) -> Self:
        return cls(
            sha1=rom_file.sha1_hash or None,
            name=rom_file.file_name,
            size=rom_file.file_size_bytes,
        )

    @classmethod
    def of_physical(cls, rom: Rom) -> Self:
        """Key a physical game by its `fs_name`, which is unique on its platform.

        Raises:
            ValueError: If the ROM is not a physical game.
        """
        if not rom.is_physical:
            raise ValueError(f"ROM {rom.id} is not a physical game")
        return cls(sha1=None, name=rom.fs_name, size=PHYSICAL_KEY_SIZE)

    @classmethod
    def of_game(cls, rom: Rom, rom_file: RomFile | None) -> Self:
        """`rom_file`'s key, or else the key of `rom` as a physical game.

        Raises:
            ValueError: there is no file and the ROM is not a physical game.
        """
        return cls.of_file(rom_file) if rom_file else cls.of_physical(rom)

    @classmethod
    def of_channel(cls, channel: Channel) -> Self:
        return cls(
            sha1=channel.target_file_hash,
            name=channel.target_file_name,
            size=channel.target_file_size,
        )

    def matches(self, other: "FileKey") -> bool:
        # A channel keyed by name before its file was hashed still matches that file.
        if self.sha1 and other.sha1:
            return self.sha1 == other.sha1
        return (self.name, self.size) == (other.name, other.size)

    def channel_columns(self) -> dict[str, str | int | None]:
        return {
            "target_file_hash": self.sha1,
            "target_file_name": self.name,
            "target_file_size": self.size,
        }

    def new_channel(
        self,
        user_id: int,
        rom_id: int,
        platform_id: int,
        label: str,
        id: uuid.UUID | None = None,
    ) -> Channel:
        """A channel keyed to this file, not yet added to a session.

        Args:
            id: the id a client chose for it, or else a generated one.
        """
        channel = Channel(
            user_id=user_id,
            rom_id=rom_id,
            platform_id=platform_id,
            label=label,
            **self.channel_columns(),
        )
        if id is not None:
            channel.id = id
        return channel
