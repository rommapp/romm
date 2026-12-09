import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from handler import dump_store
from handler.dump_store import (
    _ZSTD_MAGIC,
    COMPRESS_MIN_BYTES,
    STALE_BUILD_SECONDS,
    DumpStore,
    EmptyDumpError,
    decode,
    encode,
)

BIG_RECORD = {"Name": "Chrono Trigger", "Overview": "A long summary. " * 100}
SMALL_RECORD = "12345"


class TestEncode:
    def test_compresses_a_record_worth_compressing(self) -> None:
        stored = encode(BIG_RECORD)

        assert stored.startswith(_ZSTD_MAGIC)
        assert len(stored) < len(json.dumps(BIG_RECORD).encode())

    def test_leaves_a_short_value_as_plain_json(self) -> None:
        stored = encode(SMALL_RECORD)

        assert stored == b'"12345"'

    @pytest.mark.parametrize("payload_size", [2, COMPRESS_MIN_BYTES - 1])
    def test_stores_a_payload_under_the_threshold_verbatim(
        self, payload_size: int
    ) -> None:
        # The threshold applies to the serialized payload, quotes included.
        value = "x" * (payload_size - 2)
        stored = encode(value)

        assert not stored.startswith(_ZSTD_MAGIC)
        assert json.loads(stored) == value

    def test_compresses_a_payload_at_the_threshold(self) -> None:
        value = "x" * (COMPRESS_MIN_BYTES - 2)

        assert encode(value).startswith(_ZSTD_MAGIC)

    def test_each_write_is_a_standalone_frame(self) -> None:
        first, second = encode(BIG_RECORD), encode(BIG_RECORD)

        assert first == second
        assert decode(second) == BIG_RECORD


class TestDecode:
    @pytest.mark.parametrize("value", [BIG_RECORD, SMALL_RECORD, [], {}, 0])
    def test_round_trips_whatever_encode_wrote(self, value: Any) -> None:
        assert decode(encode(value)) == value

    def test_reads_a_plain_json_value(self) -> None:
        """A payload under the threshold is stored as JSON, so reads accept it."""
        stored = encode(SMALL_RECORD)

        assert not stored.startswith(_ZSTD_MAGIC)
        assert decode(stored) == SMALL_RECORD

    @pytest.mark.parametrize("missing", [None, b""])
    def test_returns_nothing_for_an_absent_key(self, missing: bytes | None) -> None:
        assert decode(missing) is None


@pytest.fixture
def store(tmp_path: Path) -> DumpStore:
    return DumpStore(tmp_path, "games", "v2", ("titles", "ids"))


def _build(store: DumpStore, rows: dict[str, dict[str, Any]]) -> None:
    with store.build() as writer:
        for table, records in rows.items():
            for key, value in records.items():
                writer.put(table, key, value)


class TestDumpStoreReads:
    def test_reads_back_what_a_build_wrote(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": BIG_RECORD}, "ids": {"a": SMALL_RECORD}})

        assert store.get("titles", "1") == BIG_RECORD
        assert store.get("ids", "a") == SMALL_RECORD

    def test_a_missing_key_reads_as_none(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": BIG_RECORD}})

        assert store.get("titles", "2") is None
        assert store.get("ids", "1") is None

    def test_a_store_never_built_reads_as_none(self, store: DumpStore) -> None:
        assert not store.exists()
        assert store.get("titles", "1") is None

    def test_a_file_that_cannot_be_opened_reads_as_none(
        self, store: DumpStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _build(store, {"titles": {"1": SMALL_RECORD}})

        def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise sqlite3.OperationalError("unable to open database file")

        monkeypatch.setattr(sqlite3, "connect", refuse)

        assert store.get("titles", "1") is None

    def test_an_unknown_table_is_refused(self, store: DumpStore) -> None:
        with pytest.raises(ValueError, match="no table"):
            store.get("users; DROP TABLE titles", "1")

    def test_a_later_write_of_a_key_wins(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": "first"}})
        with store.build() as writer:
            writer.put("titles", "1", "first")
            writer.put("titles", "1", "second")

        assert store.get("titles", "1") == "second"

    def test_writes_span_several_batches(
        self, store: DumpStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(dump_store, "WRITE_BATCH_SIZE", 3)
        _build(store, {"titles": {str(i): i for i in range(10)}})

        assert [store.get("titles", str(i)) for i in range(10)] == list(range(10))

    def test_reads_from_another_thread(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": SMALL_RECORD}})
        results: list[Any] = []

        thread = threading.Thread(
            target=lambda: results.append(store.get("titles", "1"))
        )
        thread.start()
        thread.join()

        assert results == [SMALL_RECORD]
        assert store.get("titles", "1") == SMALL_RECORD


class TestDumpStoreBuild:
    def test_a_rebuild_is_picked_up_by_an_open_reader(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": "old"}})
        assert store.get("titles", "1") == "old"

        _build(store, {"titles": {"1": "new"}})

        assert store.get("titles", "1") == "new"

    def test_a_rebuild_closes_the_replaced_file(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": "old"}})
        store.get("titles", "1")
        assert store._conn is not None
        old_conn = store._conn[1]

        _build(store, {"titles": {"1": "new"}})

        assert store._conn is None
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            old_conn.execute("SELECT 1")

    def test_a_swap_by_another_process_closes_the_replaced_file(
        self, store: DumpStore, tmp_path: Path
    ) -> None:
        _build(store, {"titles": {"1": "old"}})
        store.get("titles", "1")
        assert store._conn is not None
        old_conn = store._conn[1]

        other = DumpStore(tmp_path, "games", "v2", store.tables)
        _build(other, {"titles": {"1": "new"}})

        assert store.get("titles", "1") == "new"
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            old_conn.execute("SELECT 1")

    def test_a_build_missing_its_required_rows_keeps_the_previous_file(
        self, tmp_path: Path
    ) -> None:
        store = DumpStore(tmp_path, "games", "v2", ("titles", "ids"), "titles")
        _build(store, {"titles": {"1": "old"}})

        with pytest.raises(EmptyDumpError):
            _build(store, {"ids": {"a": SMALL_RECORD}})

        assert store.get("titles", "1") == "old"
        assert store.get("ids", "a") is None
        assert list(store.directory.iterdir()) == [store.path]

    def test_an_unknown_required_table_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="no table"):
            DumpStore(tmp_path, "games", "v2", ("titles",), "ids")

    def test_the_file_appears_only_once_the_build_finishes(
        self, store: DumpStore
    ) -> None:
        with store.build() as writer:
            writer.put("titles", "1", SMALL_RECORD)
            writer.flush()
            assert not store.exists()

        assert store.exists()

    def test_a_failed_build_keeps_the_previous_file(self, store: DumpStore) -> None:
        _build(store, {"titles": {"1": "old"}})

        with pytest.raises(RuntimeError), store.build() as writer:
            writer.put("titles", "1", "new")
            raise RuntimeError("dump went bad")

        assert store.get("titles", "1") == "old"
        assert list(store.directory.iterdir()) == [store.path]

    def test_a_build_drops_the_files_of_other_revisions(
        self, store: DumpStore, tmp_path: Path
    ) -> None:
        older = tmp_path / "games.v1.sqlite"
        older.write_bytes(b"")
        other_store = tmp_path / "gamesdb.v1.sqlite"
        other_store.write_bytes(b"")

        _build(store, {"titles": {"1": SMALL_RECORD}})

        assert not older.exists()
        assert other_store.exists()

    def test_a_build_clears_abandoned_temporary_files(
        self, store: DumpStore, tmp_path: Path
    ) -> None:
        abandoned = tmp_path / ".games.v2.sqlite.dead.tmp"
        abandoned.write_bytes(b"")
        stale = time.time() - STALE_BUILD_SECONDS - 1
        os.utime(abandoned, (stale, stale))
        recent = tmp_path / ".games.v2.sqlite.live.tmp"
        recent.write_bytes(b"")

        _build(store, {"titles": {"1": SMALL_RECORD}})

        assert not abandoned.exists()
        assert recent.exists()


class TestDropOtherRevisions:
    def test_returns_the_files_it_deleted(
        self, store: DumpStore, tmp_path: Path
    ) -> None:
        older = tmp_path / "games.v1.sqlite"
        older.write_bytes(b"")

        assert store.drop_other_revisions() == [older]
        assert not older.exists()

    def test_a_missing_directory_has_nothing_to_drop(self, tmp_path: Path) -> None:
        store = DumpStore(tmp_path / "absent", "games", "v2", ("titles",))

        assert store.drop_other_revisions() == []
