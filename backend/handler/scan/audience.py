"""Who a scan reports to: each user hears only about the roms and platforms they can see."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any

import socketio

from handler.auth.rom_visibility import RomVisibilityFilter, VisibilityColumns
from handler.database import db_permission_handler
from handler.socket_handler import emit_to_rooms, user_room


class ScanAudience:
    """The enabled users a scan reports to, grouped by what each of them may see."""

    def __init__(
        self,
        socket_manager: socketio.AsyncRedisManager,
        visibilities: Mapping[int, RomVisibilityFilter],
    ) -> None:
        self.socket_manager = socket_manager
        self._set_visibilities(visibilities)

    @classmethod
    def load(cls, socket_manager: socketio.AsyncRedisManager) -> "ScanAudience":
        return cls(socket_manager, db_permission_handler.get_user_visibilities())

    def reload(self) -> None:
        """Re-read every enabled user's visibility, so a change lands mid-scan."""
        self._set_visibilities(db_permission_handler.get_user_visibilities())

    def _set_visibilities(
        self, visibilities: Mapping[int, RomVisibilityFilter]
    ) -> None:
        # Users sharing a rule share one check per rom, however many there are.
        rooms_by_visibility: dict[RomVisibilityFilter, list[str]] = defaultdict(list)
        for user_id, visibility in visibilities.items():
            rooms_by_visibility[visibility].append(user_room(user_id))
        self._rooms_by_visibility = dict(rooms_by_visibility)
        self._unrestricted_rooms = self._rooms(lambda v: v.is_unrestricted)
        self._restricted_rooms = self._rooms(lambda v: not v.is_unrestricted)

    def _rooms(self, where: Callable[[RomVisibilityFilter], bool]) -> list[str]:
        return [
            room
            for visibility, rooms in self._rooms_by_visibility.items()
            if where(visibility)
            for room in rooms
        ]

    async def emit_rom(
        self,
        event: str,
        payload: Any,
        rom: VisibilityColumns,
        *,
        rating_pending: bool = False,
    ) -> None:
        """Send `payload` to the users who can see `rom`.

        Args:
            rating_pending: The rom's age rating may still arrive, so an unknown
                one is held from users with an age rule instead of read as unrated.
        """
        hold_unrated = rating_pending and rom.min_age is None
        rooms = self._rooms(
            lambda v: v.allows(rom) and not (hold_unrated and v.has_age_rule)
        )
        await emit_to_rooms(self.socket_manager, event, payload, rooms)

    async def emit_platform(self, event: str, payload: Any, platform_id: int) -> None:
        rooms = self._rooms(lambda v: platform_id not in v.hidden_platform_ids)
        await emit_to_rooms(self.socket_manager, event, payload, rooms)

    async def emit_all(self, event: str, payload: Any) -> None:
        """Send `payload`, which names no rom or platform, to every user."""
        await emit_to_rooms(
            self.socket_manager,
            event,
            payload,
            self._unrestricted_rooms + self._restricted_rooms,
        )

    async def emit_summary(self, event: str, payload: Any, redacted: Any) -> None:
        """Send `payload` to the users who see the whole library, and `redacted`
        to the rest, since its counts or wording can cover hidden entries."""
        await asyncio.gather(
            emit_to_rooms(
                self.socket_manager, event, payload, self._unrestricted_rooms
            ),
            emit_to_rooms(self.socket_manager, event, redacted, self._restricted_rooms),
        )

    async def emit_stats(self, event: str, stats: Mapping[str, int]) -> None:
        """Send scan counts, nulled for users with hidden entries they could cover."""
        await self.emit_summary(event, stats, dict.fromkeys(stats))
