"""Which provider's genres a ROM shows, by the configured metadata priority."""

from collections.abc import Mapping
from typing import Any, Final

from config.config_manager import config_manager as cm

# The provider columns with genres the `generated_genres` column can read, in
# its own fallback order. The slug in `scan.priority.metadata` is the prefix.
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


def compute_genre_source(metadata: Mapping[str, Any]) -> str | None:
    """Precompute `Rom.genre_source`, the best-ranked provider column with genres.

    Args:
        metadata: Each `GENRE_SOURCE_COLUMNS` column's value, by column name.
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
        if (column := f"{source}_metadata") in candidates:
            return column
    return candidates[0]
