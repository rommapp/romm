from pydantic import Field, field_validator

from handler.auth.constants import DEVICE_EXCLUDED_SCOPES, Scope
from models.device import DEVICE_LABEL_MAX_LENGTH, DEVICE_NAME_MAX_LENGTH
from utils.validation import ValueList

from ..base import BaseModel, UTCDatetime

# A request can never legitimately ask for more than every known scope.
_MAX_REQUESTED_SCOPES = len(Scope)
_VALID_SCOPES = {str(s) for s in Scope}


class DeviceAuthInitPayload(BaseModel):
    client_device_identifier: str = Field(
        min_length=1, max_length=DEVICE_NAME_MAX_LENGTH
    )
    name: str = Field(min_length=1, max_length=DEVICE_NAME_MAX_LENGTH)
    client: str = Field(min_length=1, max_length=DEVICE_LABEL_MAX_LENGTH)
    platform: str | None = Field(default=None, max_length=DEVICE_LABEL_MAX_LENGTH)
    client_version: str | None = Field(default=None, max_length=DEVICE_LABEL_MAX_LENGTH)
    requested_scopes: list[str] = Field(min_length=1, max_length=_MAX_REQUESTED_SCOPES)

    @field_validator("requested_scopes")
    @classmethod
    def _validate_requested_scopes(cls, value: list[str]) -> list[str]:
        # Reject invalid scopes at the boundary
        invalid = [s for s in value if s not in _VALID_SCOPES]
        if invalid:
            raise ValueError(f"Unknown scopes: {', '.join(sorted(set(invalid)))}")
        excluded = sorted(set(value) & DEVICE_EXCLUDED_SCOPES)
        if excluded:
            raise ValueError(f"A device can't hold these scopes: {', '.join(excluded)}")
        return value


class DeviceAuthInitResponse(BaseModel):
    device_code: str
    """The secret code the device polls with."""
    user_code: str
    """The short code the user enters or scans to approve the device."""
    verification_path: str = Field(
        description=(
            "Relative web-UI path (/pair/device). The client joins it with the "
            "origin it was configured to reach; the server is origin-agnostic."
        )
    )
    verification_path_complete: str = Field(
        description="Same path with ?user_code= appended, for QR display."
    )
    expires_in: int
    """How long the codes stay valid, in seconds."""
    interval: int
    """How often the device should poll, in seconds."""


class DeviceAuthPendingSchema(BaseModel):
    client_device_identifier: str
    name: str
    client: str
    platform: str | None
    client_version: str | None
    requested_scopes: list[str]
    allowed_scopes: list[str]
    expires_at: UTCDatetime


class DeviceAuthApprovePayload(BaseModel):
    user_code: str = Field(min_length=1, max_length=32)
    approved_scopes: ValueList[str] = Field(min_length=1)
    device_name: str | None = Field(default=None, max_length=DEVICE_NAME_MAX_LENGTH)
    expires_in: str | None = None


class DeviceAuthApproveResponse(BaseModel):
    device_id: str
    device_name: str | None


class DeviceAuthDenyPayload(BaseModel):
    user_code: str = Field(min_length=1, max_length=32)


class DeviceAuthTokenPayload(BaseModel):
    device_code: str = Field(min_length=1, max_length=128)


class DeviceAuthTokenResponse(BaseModel):
    id: int
    access_token: str
    device_id: str
    scopes: list[str]
    expires_at: UTCDatetime | None
