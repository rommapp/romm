from typing import Any

from fastapi import UploadFile

from handler.database import db_user_identity_handler
from handler.filesystem import fs_user_identity_handler
from models.base import with_file_name_parts
from models.platform import Platform
from models.user import User
from models.user_identity import IDENTITY_NAME_MAX_LENGTH, UserIdentity


async def _write_payload(
    file: UploadFile, user: User, platform: Platform, file_name: str
) -> dict[str, Any]:
    file_path = fs_user_identity_handler.get_identity_fs_structure(user, platform)
    await fs_user_identity_handler.write_file(
        file=file, path=file_path, filename=file_name
    )
    hashes = await fs_user_identity_handler.calculate_file_hashes(file_path, file_name)
    file_size = await fs_user_identity_handler.get_file_size(f"{file_path}/{file_name}")
    return {
        "file_name": file_name,
        "file_path": file_path,
        "file_size_bytes": file_size,
        "content_hash": hashes["md5_hash"],
    }


async def _remove_old_payload(identity: UserIdentity, new_file_name: str) -> None:
    if identity.file_name == new_file_name:
        return
    try:
        await fs_user_identity_handler.remove_file(identity.full_path)
    except FileNotFoundError:
        pass


async def upload_identity(
    user: User,
    platform: Platform,
    file: UploadFile,
    file_name: str,
    name: str,
    format_version: int | None,
) -> UserIdentity:
    default_name = (name or platform.custom_name or platform.name)[
        :IDENTITY_NAME_MAX_LENGTH
    ]
    async with fs_user_identity_handler.identity_lock(user, platform):
        existing = db_user_identity_handler.get_user_identity_by_owner_platform(
            user.id, platform.id
        )
        payload = await _write_payload(file, user, platform, file_name)
        if existing:
            updated = db_user_identity_handler.update_user_identity(
                existing.id,
                with_file_name_parts(
                    {
                        **payload,
                        "name": name or existing.name,
                        "format_version": format_version or existing.format_version,
                    }
                ),
            )
            await _remove_old_payload(existing, updated.file_name)
            return updated

        return db_user_identity_handler.add_user_identity(
            UserIdentity(
                user_id=user.id,
                platform_id=platform.id,
                name=default_name,
                format_version=format_version or 1,
                **payload,
            )
        )


async def update_identity(
    identity: UserIdentity,
    file: UploadFile | None,
    file_name: str | None,
    name: str | None,
    format_version: int | None,
) -> UserIdentity | None:
    async with fs_user_identity_handler.identity_lock(identity.user, identity.platform):
        current = db_user_identity_handler.get_user_identity(identity.id)
        if current is None:
            return None
        update_data: dict[str, Any] = {}
        if name is not None:
            update_data["name"] = name
        if format_version is not None:
            update_data["format_version"] = format_version
        if file is not None and file_name is not None:
            update_data.update(
                await _write_payload(file, current.user, current.platform, file_name)
            )
        if not update_data:
            return current

        updated = db_user_identity_handler.update_user_identity(
            current.id, with_file_name_parts(update_data)
        )
        if file is not None:
            await _remove_old_payload(current, updated.file_name)
        return updated


async def delete_identity(identity: UserIdentity) -> bool:
    async with fs_user_identity_handler.identity_lock(identity.user, identity.platform):
        current = db_user_identity_handler.get_user_identity(identity.id)
        if current is None:
            return False
        db_user_identity_handler.delete_user_identity(current.id)
        try:
            await fs_user_identity_handler.remove_file(current.full_path)
        except FileNotFoundError:
            pass
        return True
