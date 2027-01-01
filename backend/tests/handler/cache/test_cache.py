import pytest

from handler.cache.base import Cache, CacheKey, IdPage
from handler.cache.never_hit import NeverHitCache
from handler.cache.valkey import ValkeyCache
from handler.redis_handler import (
    as_text,
    redis_client,
    sync_binary_cache,
    sync_cache,
)

TTL = 60
VALUE = CacheKey[dict[str, list[int]]]("value")
IDS = CacheKey[list[int]]("ids")


@pytest.fixture(autouse=True)
def _flush_cache():
    sync_cache.flushall()
    yield
    sync_cache.flushall()


@pytest.fixture(params=["valkey", "never_hit"])
def any_cache(request: pytest.FixtureRequest) -> Cache:
    if request.param == "valkey":
        return ValkeyCache(sync_cache, namespace="t", ttl=TTL)
    return NeverHitCache()


@pytest.fixture
def valkey_cache() -> ValkeyCache:
    return ValkeyCache(sync_cache, namespace="t", ttl=TTL)


def _valkey_keys() -> set[str]:
    return {as_text(key) for key in sync_cache.keys("*")}


def test_unwritten_keys_miss(any_cache: Cache):
    snapshot = any_cache.open()

    assert snapshot.get(VALUE) is None
    assert snapshot.get_ids(IDS) is None
    assert snapshot.get_ids(IDS, 0, 10) is None


def test_nothing_is_readable_after_a_clear(any_cache: Cache):
    snapshot = any_cache.open()
    snapshot.put(VALUE, {"a": [1]})
    snapshot.put_ids(IDS, [1])

    any_cache.clear()

    assert any_cache.open().get(VALUE) is None
    assert any_cache.open().get_ids(IDS) is None


def test_a_write_from_before_a_clear_is_never_served(any_cache: Cache):
    opened_before = any_cache.open()
    any_cache.clear()

    opened_before.put(VALUE, {"a": [1]})
    opened_before.put_ids(IDS, [1])

    assert any_cache.open().get(VALUE) is None
    assert any_cache.open().get_ids(IDS) is None


def test_never_hit_misses_after_a_write():
    snapshot = NeverHitCache().open()

    snapshot.put(VALUE, {"a": [1]})
    snapshot.put_ids(IDS, [3, 2, 1])

    assert snapshot.get(VALUE) is None
    assert snapshot.get_ids(IDS) is None


def test_valkey_round_trips_values_and_ids(valkey_cache: ValkeyCache):
    valkey_cache.open().put(VALUE, {"a": [1]})
    valkey_cache.open().put_ids(IDS, [5, 4, 3, 2])

    snapshot = valkey_cache.open()
    assert snapshot.get(VALUE) == {"a": [1]}
    assert snapshot.get_ids(IDS) == IdPage([5, 4, 3, 2], 4)
    assert snapshot.get_ids(IDS, 1, 2) == IdPage([4, 3], 4)
    assert snapshot.get_ids(IDS, 2) == IdPage([3, 2], 4)
    assert snapshot.get_ids(IDS, 9, 2) == IdPage([], 4)


def test_valkey_round_trips_ids_of_every_size(valkey_cache: ValkeyCache):
    ids = [1, 127, 128, 255, 256, 65_536, 2**31 - 1]

    valkey_cache.open().put_ids(IDS, ids)

    assert valkey_cache.open().get_ids(IDS) == IdPage(ids, len(ids))


def test_valkey_ignores_ids_stored_as_a_list(valkey_cache: ValkeyCache):
    sync_cache.rpush("t:v0:ids", 1, 2, 3)

    assert valkey_cache.open().get_ids(IDS) is None
    assert valkey_cache.open().get_ids(IDS, 0, 2) is None


def test_the_binary_client_leaves_replies_undecoded():
    assert not redis_client.get_encoder().decode_responses
    assert not sync_binary_cache.get_encoder().decode_responses


def test_valkey_replaces_an_id_list(valkey_cache: ValkeyCache):
    snapshot = valkey_cache.open()
    snapshot.put_ids(IDS, [1, 2])
    snapshot.put_ids(IDS, [3])

    assert snapshot.get_ids(IDS) == IdPage([3], 1)


def test_valkey_does_not_store_an_empty_id_list(valkey_cache: ValkeyCache):
    valkey_cache.open().put_ids(IDS, [])

    assert _valkey_keys() == set()


def test_valkey_expires_everything_it_stores(valkey_cache: ValkeyCache):
    valkey_cache.open().put(VALUE, {})
    valkey_cache.open().put_ids(IDS, [1])

    assert _valkey_keys() == {"t:v0:value", "t:v0:ids:packed", "t:keys:v0"}
    assert all(0 < sync_cache.ttl(key) <= TTL for key in _valkey_keys())


def test_valkey_keeps_only_its_counter_after_a_clear(valkey_cache: ValkeyCache):
    opened_before = valkey_cache.open()
    opened_before.put(VALUE, {})
    opened_before.put_ids(IDS, [1])

    valkey_cache.clear()
    opened_before.put(VALUE, {})
    opened_before.put_ids(IDS, [1])

    assert _valkey_keys() == {"t:ver"}


def test_valkey_clears_only_its_own_namespace(valkey_cache: ValkeyCache):
    other = ValkeyCache(sync_cache, namespace="other", ttl=TTL)
    valkey_cache.open().put(VALUE, {"a": [1]})
    other.open().put(VALUE, {"b": [2]})
    sync_cache.set("session:1", "kept")

    valkey_cache.clear()

    assert valkey_cache.open().get(VALUE) is None
    assert other.open().get(VALUE) == {"b": [2]}
    assert sync_cache.exists("session:1")
