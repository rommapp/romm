from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, TIMESTAMP, Boolean, Enum, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import BaseModel

if TYPE_CHECKING:
    from models.device_save_sync import DeviceSaveSync
    from models.user import User

DEVICE_ID_MAX_LENGTH = 255
DEVICE_NAME_MAX_LENGTH = 255
DEVICE_LABEL_MAX_LENGTH = 50
DEVICE_IP_ADDRESS_MAX_LENGTH = 45
DEVICE_MAC_ADDRESS_MAX_LENGTH = 17


class SyncMode(enum.StrEnum):
    API = "api"
    FILE_TRANSFER = "file_transfer"
    PUSH_PULL = "push_pull"


@dataclass(frozen=True)
class DeviceType:
    """A preconfigured device type with its client identifier and sync mode."""

    platform: str
    client: str
    sync_mode: SyncMode


KNOWN_DEVICES: dict[str, DeviceType] = {
    "web": DeviceType(platform="Web", client="web", sync_mode=SyncMode.API),
    "grout": DeviceType(platform="muOS", client="grout", sync_mode=SyncMode.API),
    "argosy-launcher": DeviceType(
        platform="Android", client="argosy-launcher", sync_mode=SyncMode.API
    ),
    "retroarch": DeviceType(
        platform="RetroArch", client="retroarch", sync_mode=SyncMode.API
    ),
}


class Device(BaseModel):
    __tablename__ = "devices"
    __table_args__ = (
        Index(
            "ix_devices_user_client_identifier",
            "user_id",
            "client_device_identifier",
            unique=True,
        ),
        {"extend_existing": True},
    )

    id: Mapped[str] = mapped_column(String(DEVICE_ID_MAX_LENGTH), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    name: Mapped[str | None] = mapped_column(String(DEVICE_NAME_MAX_LENGTH))
    platform: Mapped[str | None] = mapped_column(String(DEVICE_LABEL_MAX_LENGTH))
    client: Mapped[str | None] = mapped_column(String(DEVICE_LABEL_MAX_LENGTH))
    client_version: Mapped[str | None] = mapped_column(String(DEVICE_LABEL_MAX_LENGTH))

    ip_address: Mapped[str | None] = mapped_column(String(DEVICE_IP_ADDRESS_MAX_LENGTH))
    mac_address: Mapped[str | None] = mapped_column(
        String(DEVICE_MAC_ADDRESS_MAX_LENGTH)
    )
    hostname: Mapped[str | None] = mapped_column(String(DEVICE_NAME_MAX_LENGTH))

    # Stable identifier supplied by the client itself (install UUID, hardware ID),
    # used to dedupe re-registrations of the same device across token resets.
    client_device_identifier: Mapped[str | None] = mapped_column(
        String(DEVICE_NAME_MAX_LENGTH)
    )

    sync_mode: Mapped[SyncMode] = mapped_column(Enum(SyncMode), default=SyncMode.API)
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sync_config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    capabilities: Mapped[dict[str, bool] | None] = mapped_column(JSON, nullable=True)

    last_seen: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), index=True
    )

    user: Mapped[User] = relationship(lazy="joined")
    save_syncs: Mapped[list[DeviceSaveSync]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
        lazy="raise",
    )
