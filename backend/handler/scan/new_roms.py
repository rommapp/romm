"""Storing the new ROMs of a library scan in groups, each group in one transaction."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final

from rq.timeouts import JobTimeoutException
from sqlalchemy.exc import IntegrityError

from handler.database import db_rom_handler
from handler.database.roms_handler import ScannedRom, StoredRom
from logger.formatter import highlight as hl
from logger.logger import log

# What a scan with no source records for a ROM without artwork.
NO_ARTWORK_PATHS: Final[dict[str, Any]] = {
    "path_cover_s": None,
    "path_cover_l": None,
    "path_manual": None,
    "path_screenshots": [],
}

MAX_GROUP_ROMS: Final = 100
# A folder ROM can hold thousands of files, and a group keeps all of its rows in memory.
MAX_GROUP_FILES: Final = 1000
# How long a read ROM can wait for its group, which limits both what a killed scan has
# to read again and how late a ROM is reported.
MAX_GROUP_DELAY_SECONDS: Final = 0.25


type _Pending = tuple[ScannedRom, asyncio.Future[StoredRom | None]]


class ReadSlot:
    """One of the scan's concurrent reads, which can end before its ROM is done."""

    def __init__(self, writer: NewRomWriter) -> None:
        self._writer = writer
        self._held = True

    def release(self) -> None:
        if self._held:
            self._held = False
            self._writer.end_read()


class NewRomWriter:
    """Groups the new ROMs that concurrent reads hand over into shared transactions."""

    def __init__(self, slots: asyncio.Semaphore, *, grouped: bool) -> None:
        """
        Args:
            slots: Limits how many ROMs are read at once.
            grouped: When False, each ROM is stored at once and keeps its slot, so
                the rows waiting for a metadata lookup never outnumber the slots.
        """
        self._slots = slots
        self.grouped = grouped
        self._unread = 0
        self._pending: list[_Pending] = []
        self._pending_files = 0
        self._timer: asyncio.TimerHandle | None = None

    def expect(self, count: int) -> None:
        """Announce reads to come, so the group is stored as soon as the last one ends."""
        self._unread += count

    @asynccontextmanager
    async def read_slot(self) -> AsyncIterator[ReadSlot]:
        """Hold a slot for one of the expected reads."""
        await self._slots.acquire()
        slot = ReadSlot(self)
        try:
            yield slot
        finally:
            slot.release()

    def end_read(self) -> None:
        self._slots.release()
        self._unread -= 1
        if self._unread <= 0:
            self._store_pending()

    async def add(self, scanned: ScannedRom, slot: ReadSlot | None) -> StoredRom | None:
        """Store a ROM along with its group.

        Returns:
            The stored row, or None when another scan already created it.
        """
        if not self.grouped or slot is None:
            return store_new_rom(scanned)

        loop = asyncio.get_running_loop()
        stored: asyncio.Future[StoredRom | None] = loop.create_future()
        self._pending.append((scanned, stored))
        self._pending_files += len(scanned.files)
        if (
            len(self._pending) >= MAX_GROUP_ROMS
            or self._pending_files >= MAX_GROUP_FILES
        ):
            self._store_pending()
        elif self._timer is None:
            self._timer = loop.call_later(MAX_GROUP_DELAY_SECONDS, self._store_pending)
        slot.release()
        return await stored

    def _store_pending(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        pending, self._pending, self._pending_files = self._pending, [], 0
        if not pending:
            return

        try:
            self._resolve(pending)
        except Exception as exc:
            _fail_waiting(pending, exc)
        finally:
            # A waiting ROM would otherwise hang the scan.
            _fail_waiting(
                pending, RuntimeError("The scan stopped while storing this ROM")
            )

    @staticmethod
    def _resolve(pending: list[_Pending]) -> None:
        results: Sequence[StoredRom | None]
        try:
            results = db_rom_handler.add_scanned_roms([rom for rom, _ in pending])
        except JobTimeoutException:
            # A signal raises this, possibly after the commit, and a retry would then
            # find every row taken.
            raise
        except Exception as exc:
            log.debug(
                f"Storing {len(pending)} ROMs one by one, as their group failed: {exc}"
            )
            for scanned, stored in pending:
                try:
                    result = store_new_rom(scanned)
                except JobTimeoutException:
                    raise
                except Exception as rom_exc:
                    _fail_waiting([(scanned, stored)], rom_exc)
                else:
                    if not stored.done():
                        stored.set_result(result)
            return
        for (_, stored), result in zip(pending, results, strict=True):
            if not stored.done():
                stored.set_result(result)


def _fail_waiting(pending: list[_Pending], exc: Exception) -> None:
    for _, stored in pending:
        if not stored.done():
            stored.set_exception(exc)


def store_new_rom(scanned: ScannedRom) -> StoredRom | None:
    """Store one ROM, leaving its files to the caller if the database refuses them.

    Returns:
        None when another scan already created the ROM.
    """
    try:
        return db_rom_handler.add_scanned_roms([scanned])[0]
    except JobTimeoutException:
        raise
    except Exception as exc:
        # MariaDB reports a file name it can't store as an IntegrityError too, so
        # only a ROM refused without its files is a duplicate.
        if scanned.files:
            stored = _store_without_files(scanned, exc)
            return stored and StoredRom(stored.rom, None)
        if not isinstance(exc, IntegrityError):
            raise
        log.debug(
            f"Skipping {hl(scanned.attrs['fs_name'])}: already created by a concurrent scan"
        )
        return None


def _store_without_files(scanned: ScannedRom, reason: Exception) -> StoredRom | None:
    log.debug(f"Storing {hl(scanned.attrs['fs_name'])} without its files: {reason}")
    # The scan of this ROM stops at its files, before the artwork search.
    attrs = {k: v for k, v in scanned.attrs.items() if k not in NO_ARTWORK_PATHS}
    return store_new_rom(ScannedRom(attrs, []))
