from __future__ import annotations

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from models.assets import EMULATOR_MAX_LENGTH, SAVE_SLOT_MAX_LENGTH, SaveLineage
from models.base import FILE_EXTENSION_MAX_LENGTH, BaseModel
from utils.database import ExactString


class DeviceSeenSlot(BaseModel):
    """A save slot and lineage a push-pull device has held, kept apart from version retention."""

    __tablename__ = "device_seen_slots"
    __table_args__ = {"extend_existing": True}

    device_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("devices.id", ondelete="CASCADE"),
        primary_key=True,
    )
    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    # Exact, like `Save.slot`, so the key matches the slot the engine looks up.
    slot: Mapped[str] = mapped_column(
        ExactString(SAVE_SLOT_MAX_LENGTH), primary_key=True
    )
    # A key column can't be null, so a save without an emulator stores "".
    emulator: Mapped[str] = mapped_column(
        ExactString(EMULATOR_MAX_LENGTH), primary_key=True
    )
    file_extension: Mapped[str] = mapped_column(
        ExactString(FILE_EXTENSION_MAX_LENGTH), primary_key=True
    )

    @property
    def lineage(self) -> SaveLineage:
        return SaveLineage(self.emulator or None, self.file_extension)
