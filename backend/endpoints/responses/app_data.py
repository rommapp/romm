from pydantic import ConfigDict

from .base import BaseModel, UTCDatetime


class AppDataEntrySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    namespace: str
    """The app's namespace, such as its client id."""
    key: str
    """The value's name within the namespace."""
    size_bytes: int
    content_hash: str
    """The MD5 of the value, also sent as its ETag."""
    updated_at: UTCDatetime


class AppDataUsageSchema(BaseModel):
    entries: list[AppDataEntrySchema]
    used_bytes: int
    """The total bytes the user's values take up."""
    max_bytes: int
    """The most bytes the user's values may take up in total."""
    max_value_bytes: int
    """The most bytes one value may take up."""
