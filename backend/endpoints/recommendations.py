from typing import Annotated

from fastapi import Query, Request

from decorators.auth import protected_route
from endpoints.responses.recommendation import RecommendedRomSchema
from endpoints.responses.rom import SimpleRomSchema
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions
from handler.database import db_play_session_handler, db_rom_handler
from handler.database.base_handler import sync_session
from handler.recommendation import recommended_roms
from utils.router import APIRouter

router = APIRouter(
    prefix="/recommendations",
    tags=["recommendations"],
)

DEFAULT_FEED_LIMIT = 20
MAX_FEED_LIMIT = 50


@protected_route(router.get, "", [Scope.ROMS_READ])
def get_recommendations(
    request: Request,
    limit: Annotated[
        int,
        Query(ge=1, le=MAX_FEED_LIMIT, description="Maximum recommendations to return"),
    ] = DEFAULT_FEED_LIMIT,
    refresh: Annotated[
        bool, Query(description="Bypass the cached feed and rank again")
    ] = False,
) -> list[RecommendedRomSchema]:
    """Personalised game recommendations for the current user.

    Ranked on demand from the similarity graph plus live play history, so a
    game played minutes ago already steers the feed.
    """
    permissions = get_permissions(request)
    feed = recommended_roms(
        request.user.id,
        limit=limit,
        permissions=permissions,
        refresh=refresh,
    )

    rom_ids = [item.rom.id for item in feed]
    with sync_session.begin() as session:
        play_times = db_play_session_handler.get_total_play_times(
            request.user.id, rom_ids, session=session
        )
        siblings_by_rom = db_rom_handler.get_siblings_for_roms(
            rom_ids,
            user_id=request.user.id,
            session=session,
            visibility=permissions.rom_visibility,
        )
    return [
        RecommendedRomSchema(
            rom=SimpleRomSchema.from_orm_with_request(
                item.rom,
                request,
                siblings=siblings_by_rom.get(item.rom.id, []),
                play_time_ms=play_times.get(item.rom.id, 0),
            ),
            score=item.score,
            reasons=item.reasons,  # type: ignore[arg-type]
            seed_rom_id=item.seed_rom_id,
            seed_rom_name=item.seed_rom_name,
        )
        for item in feed
    ]
