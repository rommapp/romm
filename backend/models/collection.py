from __future__ import annotations

import base64
import json
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import AfterValidator
from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from config import FRONTEND_RESOURCES_PATH
from models.base import BaseModel
from utils.database import CustomJSON

if TYPE_CHECKING:
    from models.rom import Rom
    from models.user import User

COLLECTION_NAME_MAX_LENGTH = 400

# Callers render a handful of covers, and every member's cover on a large
# library is megabytes per request.
MAX_COLLECTION_COVERS = 5


def _cover_urls(covers: Iterable[str | None], updated_at: datetime) -> list[str]:
    return [
        f"{FRONTEND_RESOURCES_PATH}/{cover}?ts={updated_at}"
        for cover in covers
        if cover
    ]


def _loaded[T](value: T | None) -> T:
    if value is None:
        raise RuntimeError(
            "Collection members are read through the collections handler"
        )
    return value


class Collection(BaseModel):
    __tablename__ = "collections"

    __table_args__ = (Index("ix_collections_updated_at", "updated_at"),)

    __allow_unmapped__ = True

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    name: Mapped[str] = mapped_column(String(length=COLLECTION_NAME_MAX_LENGTH))
    description: Mapped[str | None] = mapped_column(Text)
    is_public: Mapped[bool] = mapped_column(default=False)
    is_favorite: Mapped[bool] = mapped_column(default=False)
    path_cover_l: Mapped[str | None] = mapped_column(Text, default="")
    path_cover_s: Mapped[str | None] = mapped_column(Text, default="")
    url_cover: Mapped[str | None] = mapped_column(
        Text, default="", doc="URL of cover pulled from metadata providers"
    )
    # Bumped by each settings write, for If-Match checks. ROM adds and removes
    # leave it alone so they never conflict with a settings save.
    version: Mapped[int] = mapped_column(
        nullable=False, default=1, server_default=text("1")
    )

    roms: Mapped[list["Rom"]] = relationship(
        "Rom",
        secondary="collections_roms",
        collection_class=set,
        back_populates="collections",
        lazy="raise",
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    user: Mapped["User"] = relationship(lazy="joined", back_populates="collections")

    # Plain attributes the collections handler fills when it loads a collection.
    loaded_rom_ids: list[int] | None = None
    loaded_hidden_rom_ids: list[int] | None = None
    loaded_covers_small: list[str] | None = None
    loaded_covers_large: list[str] | None = None

    # Eager, since permission checks read it after the session has closed.
    editors: Mapped[list["CollectionEditor"]] = relationship(
        lazy="selectin", viewonly=True, order_by="CollectionEditor.user_id"
    )

    @property
    def owner_username(self) -> str:
        return self.user.username

    @property
    def editor_ids(self) -> list[int]:
        return [e.user_id for e in self.editors]

    def is_editable_by(self, user_id: int) -> bool:
        return user_id == self.user_id or user_id in self.editor_ids

    def is_visible_to(self, user_id: int | None) -> bool:
        return self.is_public or (user_id is not None and self.is_editable_by(user_id))

    @property
    def rom_ids(self) -> list[int]:
        """The members visible to the caller the collection was loaded for."""
        return _loaded(self.loaded_rom_ids)

    @property
    def hidden_rom_ids(self) -> list[int]:
        """The members hidden from the caller the collection was loaded for."""
        return _loaded(self.loaded_hidden_rom_ids)

    @property
    def rom_count(self) -> int:
        return len(self.rom_ids)

    @property
    def fs_resources_path(self) -> str:
        return f"collections/{str(self.id)}"

    @property
    def path_cover_small(self) -> str | None:
        return (
            f"{FRONTEND_RESOURCES_PATH}/{self.path_cover_s}?ts={self.updated_at}"
            if self.path_cover_s
            else None
        )

    @property
    def path_cover_large(self) -> str | None:
        return (
            f"{FRONTEND_RESOURCES_PATH}/{self.path_cover_l}?ts={self.updated_at}"
            if self.path_cover_l
            else None
        )

    @property
    def path_covers_small(self) -> list[str]:
        return _cover_urls(_loaded(self.loaded_covers_small), self.updated_at)

    @property
    def path_covers_large(self) -> list[str]:
        return _cover_urls(_loaded(self.loaded_covers_large), self.updated_at)

    def __repr__(self) -> str:
        return self.name


class CollectionRom(BaseModel):
    __tablename__ = "collections_roms"

    collection_id: Mapped[int] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True
    )
    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )

    __table_args__ = (
        UniqueConstraint("collection_id", "rom_id", name="unique_collection_rom"),
    )


class CollectionEditor(BaseModel):
    """A user the collection's owner allows to edit it."""

    __tablename__ = "collection_editors"

    __table_args__ = (Index("ix_collection_editors_user_id", "user_id"),)

    collection_id: Mapped[int] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    user: Mapped["User"] = relationship(lazy="joined")

    @property
    def username(self) -> str:
        return self.user.username


class VirtualCollectionRom(BaseModel):
    """Membership of a rom in a virtual collection, one row per (rom, tag).

    Maintained entirely by database triggers on ``roms``, which unnest the
    ``generated_*`` metadata columns. Reading it is a plain indexed lookup, so
    neither the collection list nor a single collection has to re-derive
    anything from raw provider metadata.
    """

    __tablename__ = "virtual_collection_roms"

    __table_args__ = (Index("idx_virtual_collection_roms_rom_id", "rom_id"),)

    type: Mapped[str] = mapped_column(String(length=50), primary_key=True)
    name: Mapped[str] = mapped_column(String(length=400), primary_key=True)
    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )

    # Denormalized so the collection list never has to touch the roms table.
    path_cover_s: Mapped[str | None] = mapped_column(Text, default="")
    path_cover_l: Mapped[str | None] = mapped_column(Text, default="")


class VirtualCollection(BaseModel):
    __tablename__ = "virtual_collections"

    # path_covers_* below are plain attributes, not columns of the view.
    __allow_unmapped__ = True

    name: Mapped[str] = mapped_column(String(length=400), primary_key=True)
    type: Mapped[str] = mapped_column(String(length=50), primary_key=True)
    description: Mapped[str | None] = mapped_column(Text)

    rom_ids: Mapped[set[int]] = mapped_column(
        CustomJSON(), default=[], doc="Rom IDs that belong to this collection"
    )

    # Resolved by the collections handler, capped at MAX_COLLECTION_COVERS.
    path_covers_s: list[str] = []
    path_covers_l: list[str] = []

    @property
    def id(self) -> str:
        # Create a reversible encoded ID
        data = json.dumps({"name": self.name, "type": self.type})
        return base64.urlsafe_b64encode(data.encode()).decode()

    @classmethod
    def from_id(cls, id_: str) -> tuple[str, str]:
        """Decode an id into its name and type, raising ValueError when malformed."""
        try:
            data = json.loads(base64.urlsafe_b64decode(id_).decode())
            name, type_ = data["name"], data["type"]
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"Invalid virtual collection id: {id_!r}") from exc
        if not isinstance(name, str) or not isinstance(type_, str):
            raise ValueError(f"Invalid virtual collection id: {id_!r}")
        return name, type_

    @property
    def rom_count(self) -> int:
        return len(self.rom_ids)

    @property
    def path_cover_small(self) -> str | None:
        return None

    @property
    def path_cover_large(self) -> str | None:
        return None

    @property
    def path_covers_small(self) -> list[str]:
        return _cover_urls(self.path_covers_s, self.updated_at)

    @property
    def path_covers_large(self) -> list[str]:
        return _cover_urls(self.path_covers_l, self.updated_at)

    __table_args__ = (
        UniqueConstraint(
            "name",
            "type",
            name="unique_virtual_collection_name_type",
        ),
    )


class SmartCollection(BaseModel):
    __tablename__ = "smart_collections"

    __table_args__ = (Index("ix_smart_collections_updated_at", "updated_at"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    name: Mapped[str] = mapped_column(String(length=COLLECTION_NAME_MAX_LENGTH))
    description: Mapped[str | None] = mapped_column(Text)
    is_public: Mapped[bool] = mapped_column(default=False)
    rom_ids: Mapped[list[int]] = mapped_column(
        CustomJSON(), default=[], doc="Rom IDs that belong to this smart collection"
    )
    path_covers_small: Mapped[list[str]] = mapped_column(CustomJSON(), default=[])
    path_covers_large: Mapped[list[str]] = mapped_column(CustomJSON(), default=[])

    filter_criteria: Mapped[dict[str, Any]] = mapped_column(
        CustomJSON(),
        default=dict,
        doc="JSON object containing all filter criteria for the smart collection",
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    user: Mapped["User"] = relationship(
        lazy="joined", back_populates="smart_collections"
    )

    @property
    def owner_username(self) -> str:
        return self.user.username

    @property
    def rom_count(self) -> int:
        return len(self.rom_ids)

    @property
    def path_cover_small(self) -> str | None:
        return None

    @property
    def path_cover_large(self) -> str | None:
        return None

    @property
    def filter_summary(self) -> str:
        return json.dumps(self.filter_criteria)

    def __repr__(self) -> str:
        return self.name


def _validate_virtual_collection_id(id_: str | None) -> str | None:
    if id_ is not None:
        VirtualCollection.from_id(id_)
    return id_


# A request parameter naming a virtual collection; a malformed id is a 422.
VirtualCollectionId = Annotated[
    str | None, AfterValidator(_validate_virtual_collection_id)
]
