"""Which provider's genres a ROM shows, by the configured metadata priority."""

from collections.abc import Mapping
from typing import Any, Final

from config.config_manager import config_manager as cm

# The provider columns whose genres `generated_genres` can read, in its fallback
# order. Each column's prefix is the provider's slug in `scan.priority.metadata`.
GENRE_SOURCE_COLUMNS: Final = (
    "igdb_metadata",
    "moby_metadata",
    "ss_metadata",
    "launchbox_metadata",
    "ra_metadata",
    "flashpoint_metadata",
    "gamelist_metadata",
    "steam_metadata",
    "gog_metadata",
    "arcadedb_metadata",
    "ifdb_metadata",
)

# The ROM columns `compute_genre_source` reads, so writers know when to recompute it.
GENRE_INPUT_COLUMNS: Final = (*GENRE_SOURCE_COLUMNS, "hasheous_metadata")


def compute_genre_source(metadata: Mapping[str, Any]) -> str | None:
    """Precompute `Rom.genre_source`, the best-ranked provider column with genres.

    Args:
        metadata: Each `GENRE_INPUT_COLUMNS` column's value, by column name.
    """
    candidates = [
        column
        for column in GENRE_SOURCE_COLUMNS
        if isinstance(blob := metadata.get(column), Mapping) and blob.get("genres")
    ]
    # Reading the priority parses config.yml, so skip it when nothing competes.
    if len(candidates) < 2:
        return next(iter(candidates), None)

    for source in cm.get_config().SCAN_METADATA_PRIORITY:
        column = f"{source}_metadata"
        # Hasheous stores the genres it finds in IGDB's column.
        if source == "hasheous" and metadata.get(column):
            column = "igdb_metadata"
        if column in candidates:
            return column
    return candidates[0]
