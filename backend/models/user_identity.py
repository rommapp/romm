from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from models.assets import CONTENT_HASH_MAX_LENGTH
from models.base import FILE_NAME_MAX_LENGTH, BaseModel


class UserIdentity(BaseModel):
    """A user's console identity payload for one platform, opaque to RomM."""

    __tablename__ = "user_identities"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    platform_id: Mapped[int] = mapped_column(
        ForeignKey("platforms.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    file_name: Mapped[str] = mapped_column(String(length=FILE_NAME_MAX_LENGTH))
    file_size_bytes: Mapped[int] = mapped_column(BigInteger())
    content_hash: Mapped[str] = mapped_column(String(length=CONTENT_HASH_MAX_LENGTH))
