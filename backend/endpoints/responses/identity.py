from typing import Any, NotRequired, TypedDict, get_type_hints

from pydantic import ConfigDict
from starlette.requests import Request

from handler.metadata.ra_handler import RAUserProgression
from handler.steam_library.achievements import SteamUserProgression
from models.user import Role, User
from utils.auth import current_device_id
from utils.urls import get_public_base_url

from .base import BaseModel, UTCDatetime

RAProgression = TypedDict(  # type: ignore[misc]
    "RAProgression",
    {k: NotRequired[v] for k, v in get_type_hints(RAUserProgression).items()},
    total=False,
)
SteamProgression = TypedDict(  # type: ignore[misc]
    "SteamProgression",
    {k: NotRequired[v] for k, v in get_type_hints(SteamUserProgression).items()},
    total=False,
)


class UserSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str | None
    enabled: bool
    """Whether the user can sign in."""
    role: Role
    permission_group_id: int | None = None
    oauth_scopes: list[str]
    has_password: bool
    email_managed_by_oidc: bool
    avatar_path: str
    last_login: UTCDatetime | None
    last_active: UTCDatetime | None
    ra_username: str | None = None
    ra_progression: RAProgression | None = None
    steam_id: str | None = None
    steam_persona_name: str | None = None
    steam_progression: SteamProgression | None = None
    ra_login_stored: bool = False
    """True when the user has linked a RetroAchievements account. The stored login is never sent."""
    ui_settings: dict[str, Any] | None = None
    current_device_id: str | None = None
    """The ID of the device making the request, when there is one."""

    created_at: UTCDatetime
    updated_at: UTCDatetime

    @classmethod
    def from_orm_with_request(
        cls, db_user: User | None, request: Request
    ) -> "UserSchema | None":
        if not db_user:
            return None

        schema = cls.model_validate(db_user)
        schema.current_device_id = current_device_id(request)
        return schema


class InviteLinkSchema(BaseModel):
    token: str
    url: str | None = None

    @classmethod
    def from_token(cls, token: str) -> "InviteLinkSchema":
        base_url = get_public_base_url()
        return cls(
            token=token,
            url=f"{base_url}/register?token={token}" if base_url else None,
        )


class SteamLoginSchema(BaseModel):
    """Where to send the browser to sign in through Steam."""

    url: str
