"""Every table a RomM release has made, which an undo may drop and rebuild."""

from models import load_all_models
from models.base import BaseModel


def own_tables() -> frozenset[str]:
    load_all_models()
    return frozenset(BaseModel.metadata.tables)
