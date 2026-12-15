"""Streaming session routes.

Reads gate on ROMS_READ; anything that creates, controls or releases a session
gates on ROMS_USER_WRITE, matching the play-session routes. ROMS_USER_WRITE is
always-on for authenticated users, so this costs no real user anything, but it
is absent from READ_SCOPES -- which is all KIOSK_MODE hands an anonymous
visitor. Without it, kiosk visitors (who all share one synthetic user, so
session ownership cannot separate them) could claim sessions and overwrite
each other's save states.

On top of the scopes, the `streaming` permission grant decides who sees
streaming, joins a session (read) and starts one (read and write).
"""

from islands.streaming.endpoints.admin import router as admin_router
from islands.streaming.endpoints.catalog import router as catalog_router
from islands.streaming.endpoints.claim import router as claim_router
from islands.streaming.endpoints.controls import router as controls_router
from islands.streaming.endpoints.swap import router as swap_router
from utils.router import APIRouter

router = APIRouter(prefix="/streaming", tags=["streaming"])
router.include_router(catalog_router)
router.include_router(claim_router)
router.include_router(controls_router)
router.include_router(swap_router)
router.include_router(admin_router)
