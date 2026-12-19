import enum
from datetime import timedelta
from typing import Final

ALGORITHM: Final = "HS256"
DEFAULT_OAUTH_TOKEN_EXPIRY: Final = timedelta(minutes=15)
# Name of the session cookie set by RedisSessionMiddleware (see main.py). Shared
# so the socket log-stream handshake reads the same cookie the middleware writes.
SESSION_COOKIE_NAME: Final = "romm_session"
CLIENT_TOKEN_PREFIX: Final = "rmm_"


class Scope(enum.StrEnum):
    ME_READ = "me.read"
    ME_WRITE = "me.write"
    ROMS_READ = "roms.read"
    ROMS_WRITE = "roms.write"
    ROMS_USER_READ = "roms.user.read"
    ROMS_USER_WRITE = "roms.user.write"
    PLATFORMS_READ = "platforms.read"
    PLATFORMS_WRITE = "platforms.write"
    ASSETS_READ = "assets.read"
    ASSETS_WRITE = "assets.write"
    DEVICES_READ = "devices.read"
    DEVICES_WRITE = "devices.write"
    FIRMWARE_READ = "firmware.read"
    FIRMWARE_WRITE = "firmware.write"
    USER_IDENTITIES_READ = "user_identities.read"
    USER_IDENTITIES_WRITE = "user_identities.write"
    COLLECTIONS_READ = "collections.read"
    COLLECTIONS_WRITE = "collections.write"
    PLAYLISTS_READ = "playlists.read"
    PLAYLISTS_WRITE = "playlists.write"
    USERS_READ = "users.read"
    USERS_WRITE = "users.write"
    TASKS_RUN = "tasks.run"
    LOGS_READ = "logs.read"


READ_SCOPES_MAP: Final = {
    Scope.ME_READ: "View your profile",
    Scope.ROMS_READ: "View ROMs",
    Scope.PLATFORMS_READ: "View platforms",
    Scope.ASSETS_READ: "View assets",
    Scope.DEVICES_READ: "View devices",
    Scope.FIRMWARE_READ: "View firmware",
    Scope.USER_IDENTITIES_READ: "View user identities",
    Scope.ROMS_USER_READ: "View user-rom properties",
    Scope.COLLECTIONS_READ: "View collections",
    Scope.PLAYLISTS_READ: "View music playlists",
}

WRITE_SCOPES_MAP: Final = {
    Scope.ME_WRITE: "Modify your profile",
    Scope.ASSETS_WRITE: "Modify assets",
    Scope.USER_IDENTITIES_WRITE: "Modify user identities",
    Scope.DEVICES_WRITE: "Modify devices",
    Scope.ROMS_USER_WRITE: "Modify user-rom properties",
    Scope.COLLECTIONS_WRITE: "Modify collections",
    Scope.PLAYLISTS_WRITE: "Modify music playlists",
}

EDIT_SCOPES_MAP: Final = {
    Scope.ROMS_WRITE: "Modify ROMs",
    Scope.PLATFORMS_WRITE: "Modify platforms",
    Scope.FIRMWARE_WRITE: "Modify firmware",
}

FULL_SCOPES_MAP: Final = {
    Scope.USERS_READ: "View users",
    Scope.USERS_WRITE: "Modify users",
    Scope.TASKS_RUN: "Run tasks",
    Scope.LOGS_READ: "View backend logs",
}

READ_SCOPES: Final = list(READ_SCOPES_MAP.keys())
WRITE_SCOPES: Final = READ_SCOPES + list(WRITE_SCOPES_MAP.keys())
EDIT_SCOPES: Final = WRITE_SCOPES + list(EDIT_SCOPES_MAP.keys())
FULL_SCOPES: Final = EDIT_SCOPES + list(FULL_SCOPES_MAP.keys())

# Managing users would let a paired device mint credentials that aren't bound to it.
DEVICE_EXCLUDED_SCOPES: Final = frozenset({Scope.USERS_READ, Scope.USERS_WRITE})


class TokenPurpose(enum.StrEnum):
    INVITE = "invite"
    RESET = "reset"
