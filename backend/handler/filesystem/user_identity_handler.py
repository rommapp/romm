import os
from pathlib import Path

from config import ASSETS_BASE_PATH
from models.platform import Platform
from models.user import User

from .firmware_handler import FSFirmwareHandler


class FSUserIdentityHandler(FSFirmwareHandler):
    def __init__(self) -> None:
        super().__init__()
        self.base_path = Path(ASSETS_BASE_PATH)

    def get_identity_fs_structure(self, user: User, platform: Platform) -> str:
        return os.path.join(
            "users", user.fs_safe_folder_name, "identities", platform.fs_slug
        )
