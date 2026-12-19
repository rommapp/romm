from pydantic import ConfigDict

from .base import BaseModel, UTCDatetime


class UserIdentitySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    platform_id: int
    name: str
    format_version: int
    file_name: str
    file_name_no_tags: str
    file_name_no_ext: str
    file_extension: str
    file_path: str
    file_size_bytes: int
    full_path: str
    content_hash: str | None
    missing_from_fs: bool
    created_at: UTCDatetime
    updated_at: UTCDatetime
