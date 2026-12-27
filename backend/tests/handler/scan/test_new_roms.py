import asyncio
from collections.abc import Iterator, Sequence

import pytest
from rq.timeouts import JobTimeoutException
from sqlalchemy.exc import DataError, IntegrityError
from tests.factories import make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.roms_handler import ScannedRom, StoredRom
from handler.scan import new_roms
from handler.scan.new_roms import (
    MAX_GROUP_FILES,
    MAX_GROUP_ROMS,
    NewRomWriter,
    store_new_rom,
)
from models.base import FILE_NAME_MAX_LENGTH
from models.platform import Platform
from models.rom import Rom, RomFile

# Far under the group delay `no_timer` sets, so only a lost waiter gets here.
DEADLINE_SECONDS = 20


@pytest.fixture
def no_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(new_roms, "MAX_GROUP_DELAY_SECONDS", 3600)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The file names of each group handed to a database that stores anything."""
    stored: list[list[str]] = []

    def store(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
        stored.append([rom.attrs["fs_name"] for rom in scanned])
        return [StoredRom(Rom(**rom.attrs), list(rom.files)) for rom in scanned]

    monkeypatch.setattr(db_rom_handler, "add_scanned_roms", store)
    return stored


@pytest.fixture
def transactions(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """The size of each group handed to the real database."""
    sizes: list[int] = []
    store = db_rom_handler.add_scanned_roms

    def record(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
        sizes.append(len(scanned))
        return store(scanned)

    monkeypatch.setattr(db_rom_handler, "add_scanned_roms", record)
    yield sizes


def scanned_rom(fs_name: str, *, platform_id: int = 1, files: int = 1) -> ScannedRom:
    fs_path = "test_platform_slug/roms"
    return ScannedRom(
        {"platform_id": platform_id, "fs_name": fs_name, "fs_path": fs_path},
        [
            RomFile(
                file_name=f"{i}-{fs_name}"[:FILE_NAME_MAX_LENGTH], file_path=fs_path
            )
            for i in range(files)
        ],
    )


def make_writer(*, slots: int = 1, grouped: bool = True) -> NewRomWriter:
    return NewRomWriter(asyncio.Semaphore(slots), grouped=grouped)


async def read(writer: NewRomWriter, scanned: ScannedRom) -> StoredRom | None:
    async with writer.read_slot() as slot:
        return await writer.add(scanned, slot)


async def settle() -> None:
    """Let every task that can still move run until it waits."""
    for _ in range(MAX_GROUP_ROMS * 5):
        await asyncio.sleep(0)


def stored_names(platform: Platform) -> set[str]:
    return {
        rom.fs_name
        for rom in db_rom_handler.get_roms_scalar(
            platform_ids=[platform.id], visibility=UNRESTRICTED
        )
    }


@pytest.mark.usefixtures("no_timer")
class TestGrouping:
    async def test_a_waiting_rom_frees_its_slot_for_the_next_read(self, groups):
        """One slot would otherwise never collect more than one ROM."""
        writer = make_writer(slots=1)
        writer.expect(3)

        async with asyncio.timeout(DEADLINE_SECONDS):
            stored = await asyncio.gather(
                *(read(writer, scanned_rom(name)) for name in ("a", "b", "c"))
            )

        assert groups == [["a", "b", "c"]]
        assert [s.rom.fs_name for s in stored if s] == ["a", "b", "c"]

    async def test_a_full_group_is_stored_while_more_reads_are_expected(self, groups):
        writer = make_writer()
        writer.expect(MAX_GROUP_ROMS + 2)
        reads = [
            asyncio.create_task(read(writer, scanned_rom(str(i))))
            for i in range(MAX_GROUP_ROMS + 1)
        ]
        await settle()

        assert [len(group) for group in groups] == [MAX_GROUP_ROMS]
        assert [task.done() for task in reads] == [True] * MAX_GROUP_ROMS + [False]

        async with asyncio.timeout(DEADLINE_SECONDS):
            await read(writer, scanned_rom("last"))
            await asyncio.gather(*reads)
        assert [len(group) for group in groups] == [MAX_GROUP_ROMS, 2]

    async def test_a_group_is_stored_once_it_holds_enough_files(self, groups):
        writer = make_writer()
        writer.expect(5)
        half = MAX_GROUP_FILES // 2
        reads = [
            asyncio.create_task(read(writer, scanned_rom(name, files=files)))
            for name, files in (("a", half), ("b", half - 1))
        ]
        await settle()
        assert groups == []

        reads.append(asyncio.create_task(read(writer, scanned_rom("c", files=1))))
        await settle()
        assert groups == [["a", "b", "c"]]

        # The count starts over, or every later ROM would be stored alone.
        reads.append(asyncio.create_task(read(writer, scanned_rom("d", files=1))))
        await settle()
        assert len(groups) == 1

        async with asyncio.timeout(DEADLINE_SECONDS):
            await read(writer, scanned_rom("e"))
            await asyncio.gather(*reads)

    async def test_reads_announced_later_group_again(self, groups):
        writer = make_writer(slots=2)
        async with asyncio.timeout(DEADLINE_SECONDS):
            for batch in (("a", "b"), ("c", "d")):
                writer.expect(len(batch))
                await asyncio.gather(*(read(writer, scanned_rom(n)) for n in batch))

        assert groups == [["a", "b"], ["c", "d"]]

    @pytest.mark.parametrize("raises", [True, False], ids=["raises", "returns-early"])
    async def test_a_read_without_a_rom_still_counts_as_ended(self, groups, raises):
        writer = make_writer(slots=1)
        writer.expect(3)

        async def read_nothing() -> None:
            async with writer.read_slot():
                if raises:
                    raise OSError("unreadable")

        async with asyncio.timeout(DEADLINE_SECONDS):
            first, second, *_ = await asyncio.gather(
                read(writer, scanned_rom("a")),
                read(writer, scanned_rom("b")),
                read_nothing(),
                return_exceptions=True,
            )

        assert isinstance(first, StoredRom) and isinstance(second, StoredRom)
        assert groups == [["a", "b"]]

    async def test_a_released_slot_is_released_once(self, groups):
        """A second release would let more reads run than there are workers."""
        slots = asyncio.Semaphore(1)
        writer = NewRomWriter(slots, grouped=True)
        writer.expect(1)

        await read(writer, scanned_rom("a"))

        await slots.acquire()
        assert slots.locked()

    async def test_a_cancelled_waiter_leaves_the_others_stored(self, groups):
        writer = make_writer(slots=1)
        writer.expect(4)
        reads = [
            asyncio.create_task(read(writer, scanned_rom(name)))
            for name in ("a", "b", "c")
        ]
        await settle()
        reads[0].cancel()
        await settle()

        async with asyncio.timeout(DEADLINE_SECONDS):
            last = await read(writer, scanned_rom("d"))
            results = await asyncio.gather(*reads, return_exceptions=True)
        assert len(groups) == 1

        assert last is not None
        assert isinstance(results[0], asyncio.CancelledError)
        assert [r.rom.fs_name for r in results[1:] if isinstance(r, StoredRom)] == [
            "b",
            "c",
        ]

    async def test_a_cancelled_waiter_leaves_the_others_stored_one_by_one(
        self, monkeypatch
    ):
        def fail(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
            if len(scanned) > 1 or scanned[0].attrs["fs_name"] == "bad":
                raise RuntimeError("refused")
            return [StoredRom(Rom(**scanned[0].attrs), [])]

        monkeypatch.setattr(db_rom_handler, "add_scanned_roms", fail)
        writer = make_writer(slots=1)
        writer.expect(4)
        reads = [
            asyncio.create_task(read(writer, scanned_rom(name)))
            for name in ("a", "bad", "c")
        ]
        await settle()
        reads[0].cancel()
        reads[1].cancel()
        await settle()

        async with asyncio.timeout(DEADLINE_SECONDS):
            assert await read(writer, scanned_rom("d")) is not None
            assert await reads[2] is not None


class TestTimer:
    async def test_a_slow_read_does_not_hold_back_the_group(self, groups, monkeypatch):
        monkeypatch.setattr(new_roms, "MAX_GROUP_DELAY_SECONDS", 0.05)
        writer = make_writer(slots=2)
        writer.expect(3)

        async with asyncio.timeout(DEADLINE_SECONDS):
            await asyncio.gather(*(read(writer, scanned_rom(n)) for n in ("a", "b")))
            assert groups == [["a", "b"]]
            # The timer starts again for the next group.
            writer.expect(1)
            await read(writer, scanned_rom("c"))

        assert groups == [["a", "b"], ["c"]]


@pytest.mark.usefixtures("no_timer")
class TestUngrouped:
    async def test_each_rom_is_stored_at_once_and_keeps_its_slot(self, groups):
        writer = make_writer(slots=1, grouped=False)
        writer.expect(2)
        looked_up = asyncio.Event()

        async def read_and_look_up(name: str) -> None:
            async with writer.read_slot() as slot:
                await writer.add(scanned_rom(name), slot)
                await looked_up.wait()

        reads = [asyncio.create_task(read_and_look_up(name)) for name in ("a", "b")]
        await settle()
        assert groups == [["a"]]

        looked_up.set()
        async with asyncio.timeout(DEADLINE_SECONDS):
            await asyncio.gather(*reads)
        assert groups == [["a"], ["b"]]

    async def test_a_rom_without_a_slot_is_stored_at_once(self, groups):
        async with asyncio.timeout(DEADLINE_SECONDS):
            assert await make_writer().add(scanned_rom("a"), None) is not None

        assert groups == [["a"]]


@pytest.mark.usefixtures("no_timer")
class TestFailures:
    async def _read_all(
        self, scanned: Sequence[ScannedRom]
    ) -> list[StoredRom | BaseException | None]:
        writer = make_writer(slots=2)
        writer.expect(len(scanned))
        async with asyncio.timeout(DEADLINE_SECONDS):
            return await asyncio.gather(
                *(read(writer, rom) for rom in scanned), return_exceptions=True
            )

    async def test_a_rom_that_already_exists_is_the_only_one_skipped(
        self, platform: Platform, transactions: list[int]
    ):
        make_rom(platform, "taken")

        results = await self._read_all(
            [
                scanned_rom(name, platform_id=platform.id)
                for name in ("a.zip", "taken.zip", "b.zip")
            ]
        )

        assert [isinstance(r, StoredRom) for r in results] == [True, False, True]
        assert results[1] is None
        assert stored_names(platform) == {"a.zip", "taken.zip", "b.zip"}
        # The taken one is tried again without its files.
        assert transactions == [3, 1, 1, 1, 1]

    async def test_a_rom_listed_twice_in_a_group_is_stored_once(
        self, platform: Platform
    ):
        results = await self._read_all(
            [scanned_rom("a.zip", platform_id=platform.id)] * 2
        )

        assert isinstance(results[0], StoredRom)
        assert results[1] is None

    async def test_a_rom_the_database_refuses_fails_alone(self, platform: Platform):
        too_long = "x" * (FILE_NAME_MAX_LENGTH + 1)

        first, refused, last = await self._read_all(
            [
                scanned_rom(name, platform_id=platform.id)
                for name in ("a.zip", too_long, "b.zip")
            ]
        )

        assert isinstance(first, StoredRom) and isinstance(last, StoredRom)
        assert isinstance(refused, DataError)
        assert stored_names(platform) == {"a.zip", "b.zip"}

    @pytest.mark.parametrize(
        ("times_out_at", "stored_first"),
        [(1, []), (3, ["a"])],
        ids=["storing-the-group", "storing-one-by-one"],
    )
    async def test_a_timed_out_job_fails_every_waiter_without_a_retry(
        self,
        monkeypatch: pytest.MonkeyPatch,
        times_out_at: int,
        stored_first: list[str],
    ):
        """The signal can come after the commit, when a retry finds every row taken."""
        calls = 0

        def store(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
            nonlocal calls
            calls += 1
            if calls == times_out_at:
                raise JobTimeoutException("too long")
            if len(scanned) > 1:
                raise RuntimeError("refused")
            return [StoredRom(Rom(**scanned[0].attrs), [])]

        monkeypatch.setattr(db_rom_handler, "add_scanned_roms", store)

        results = await self._read_all([scanned_rom(name) for name in ("a", "b", "c")])

        stored = [r.rom.fs_name for r in results if isinstance(r, StoredRom)]
        assert stored == stored_first
        assert all(
            isinstance(r, JobTimeoutException) for r in results[len(stored_first) :]
        )
        assert calls == times_out_at

    async def test_each_rom_gets_its_own_row(self, platform: Platform):
        names = [f"{i}.zip" for i in range(5)]

        results = await self._read_all(
            [scanned_rom(name, platform_id=platform.id) for name in names]
        )

        assert [r.rom.fs_name for r in results if isinstance(r, StoredRom)] == names


def test_store_new_rom_raises_what_is_not_a_duplicate(monkeypatch: pytest.MonkeyPatch):
    def fail(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
        raise RuntimeError("lost the database")

    monkeypatch.setattr(db_rom_handler, "add_scanned_roms", fail)

    with pytest.raises(RuntimeError, match="lost the database"):
        store_new_rom(scanned_rom("a"))


def test_store_new_rom_skips_a_duplicate(platform: Platform):
    scanned = scanned_rom("a.zip", platform_id=platform.id)

    assert store_new_rom(scanned) is not None
    assert store_new_rom(scanned) is None
    with pytest.raises(IntegrityError):
        db_rom_handler.add_scanned_roms([scanned])
