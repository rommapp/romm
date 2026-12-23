from typing import Annotated

from fastapi import Query, Request

from decorators.auth import protected_route
from endpoints.responses.stats import StatsReturn
from handler.auth.constants import Scope
from handler.auth.dependencies import get_rom_visibility_filter
from handler.database import db_stats_handler
from utils.router import APIRouter

router = APIRouter(
    prefix="/stats",
    tags=["stats"],
)


@protected_route(router.get, "", [Scope.ROMS_READ])
def stats(
    request: Request,
    include_platform_stats: Annotated[
        bool,
        Query(
            description=(
                "Whether to add `METADATA_COVERAGE`, `REGION_BREAKDOWN` and"
                " `PLAYTIME_BY_PLATFORM`, each broken down by platform."
            )
        ),
    ] = False,
) -> StatsReturn:
    """Get library statistics, counting only what the caller can see. Playtime covers only the caller's own sessions."""

    visibility = get_rom_visibility_filter(request)
    play_time = db_stats_handler.get_play_time_by_platform(request.user.id, visibility)

    result: StatsReturn = {
        "PLATFORMS": db_stats_handler.get_platforms_count(visibility),
        "ROMS": db_stats_handler.get_roms_count(visibility),
        "SAVES": db_stats_handler.get_saves_count(visibility),
        "STATES": db_stats_handler.get_states_count(visibility),
        "SCREENSHOTS": db_stats_handler.get_screenshots_count(visibility),
        "TOTAL_FILESIZE_BYTES": db_stats_handler.get_total_filesize(visibility),
        "PLAYTIME_MS": sum(play_time.values()),
    }

    if include_platform_stats:
        result["METADATA_COVERAGE"] = (
            db_stats_handler.get_metadata_coverage_by_platform(visibility)
        )
        result["REGION_BREAKDOWN"] = db_stats_handler.get_region_breakdown_by_platform(
            visibility
        )
        result["PLAYTIME_BY_PLATFORM"] = play_time

    return result
