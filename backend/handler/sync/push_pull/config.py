"""What `Device.sync_config` holds for a push-pull device reached over SSH."""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from models.assets import EMULATOR_MAX_LENGTH

SaveUnit = Literal["file", "folder"]
# More than one for every platform RomM knows.
MAX_SAVE_DIRECTORIES: Final = 1000


class SaveDirectory(BaseModel):
    """A directory on the device whose entries are saves of one platform."""

    model_config = ConfigDict(extra="forbid")

    platform_slug: Annotated[str, Field(min_length=1, max_length=100)]
    path: Annotated[str, Field(min_length=1, max_length=1024)]
    # A folder unit is one save made of every file inside it, such as a PSP save.
    unit: SaveUnit = "file"
    extension: Annotated[str | None, Field(max_length=16)] = None
    emulator: Annotated[
        str | None, Field(min_length=1, max_length=EMULATOR_MAX_LENGTH)
    ] = None

    @field_validator("path")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("must be an absolute path")
        return value.rstrip("/") or "/"

    @field_validator("extension")
    @classmethod
    def _dotted(cls, value: str | None) -> str | None:
        if not value:
            return None
        return value.lower() if value.startswith(".") else f".{value.lower()}"


class SshSyncConfig(BaseModel):
    """How to reach the device over SSH, and where its saves are."""

    model_config = ConfigDict(extra="forbid")

    ssh_host: Annotated[str, Field(min_length=1, max_length=255)]
    ssh_port: Annotated[int, Field(ge=1, le=65535)] = 22
    ssh_username: Annotated[str, Field(min_length=1, max_length=255)] = "root"
    ssh_password: str | None = None
    save_directories: Annotated[
        list[SaveDirectory], Field(min_length=1, max_length=MAX_SAVE_DIRECTORIES)
    ]


def _error_messages(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, error['loc'])) or 'sync_config'}: "
        f"{error['msg'].removeprefix('Value error, ')}"
        for error in exc.errors()
    )


def validated_sync_config(sync_config: dict[str, Any] | None) -> dict[str, Any]:
    """A push-pull device's `sync_config` as stored.

    Raises:
        ValueError: The settings are missing or invalid.
    """
    try:
        config = SshSyncConfig.model_validate(sync_config or {})
    except ValidationError as exc:
        raise ValueError(
            f"Invalid push-pull settings ({_error_messages(exc)})"
        ) from exc
    return config.model_dump(exclude_none=True)
