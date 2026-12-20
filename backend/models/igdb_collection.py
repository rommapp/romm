from enum import StrEnum
from typing import NamedTuple

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from models.base import BaseModel
from models.collection import COLLECTION_NAME_MAX_LENGTH


class IGDBCollectionRelationType(StrEnum):
    SUBSERIES = "subseries"
    SPIN_OFF_SERIES = "spin_off_series"
    STORY_ARC = "story_arc"


class RelatedVirtualCollection(NamedTuple):
    """A virtual collection linked to another by an IGDB relation."""

    id: str
    name: str
    relation_type: IGDBCollectionRelationType
    rom_count: int


class IGDBCollection(BaseModel):
    """An IGDB collection, kept so its relations can be resolved by name."""

    __tablename__ = "igdb_collections"

    __table_args__ = (Index("ix_igdb_collections_name", "name"),)

    igdb_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(length=COLLECTION_NAME_MAX_LENGTH))
    slug: Mapped[str | None] = mapped_column(String(length=COLLECTION_NAME_MAX_LENGTH))
    url: Mapped[str | None] = mapped_column(Text)


class IGDBCollectionRelation(BaseModel):
    """A directed link between two IGDB collections, from a series to a part of it."""

    __tablename__ = "igdb_collection_relations"

    __table_args__ = (
        Index("ix_igdb_collection_relations_parent_id", "parent_id"),
        Index("ix_igdb_collection_relations_child_id", "child_id"),
    )

    igdb_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    parent_id: Mapped[int] = mapped_column(
        ForeignKey("igdb_collections.igdb_id", ondelete="CASCADE")
    )
    child_id: Mapped[int] = mapped_column(
        ForeignKey("igdb_collections.igdb_id", ondelete="CASCADE")
    )
    relation_type: Mapped[IGDBCollectionRelationType] = mapped_column(String(length=32))
