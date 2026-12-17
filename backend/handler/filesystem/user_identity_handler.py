import asyncio
import fcntl
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from config import ASSETS_BASE_PATH
from models.platform import Platform
from models.user import User

from .firmware_handler import FSFirmwareHandler

_IDENTITY_LOCK_NAME = ".romm_identity_{platform_id}.lock"


def _acquire_identity_lock(lock_path: Path) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


class FSUserIdentityHandler(FSFirmwareHandler):
    def __init__(self) -> None:
        super().__init__()
        self.base_path = Path(ASSETS_BASE_PATH)

    def get_identity_fs_structure(self, user: User, platform: Platform) -> str:
        return os.path.join(
            "users", user.fs_safe_folder_name, "identities", platform.fs_slug
        )

    @asynccontextmanager
    async def identity_lock(
        self, user: User, platform: Platform
    ) -> AsyncIterator[None]:
        """Serialize identity changes for one owner and platform across workers."""
        folder = self.validate_path(self.get_identity_fs_structure(user, platform))
        lock = await self._get_file_lock(str(folder))
        async with lock:
            lock_path = folder.parent / _IDENTITY_LOCK_NAME.format(
                platform_id=platform.id
            )
            fd = await asyncio.to_thread(_acquire_identity_lock, lock_path)
            try:
                yield
            finally:
                await asyncio.to_thread(os.close, fd)
