import pytest

from handler.cache.base import Cache, CacheKey, IdPage, Version
from handler.cache.never_hit import NeverHitCache
from handler.cache.valkey import ValkeyCache
from handler.redis_handler import as_text, sync_cache

TTL = 60
VALUE = CacheKey[dict[str, list[int]]]("t:value")
IDS = CacheKey[list[int]]("t:ids")
CURRENT = Version("t", "0")
STALE = Version("t", "8")


@pytest.fixture(autouse=True)
def _flush_cache():
    sync_cache.flushall()
    yield
    sync_cache.flushall()


@pytest.fixture(params=["valkey", "never_hit"])
def any_cache(request: pytest.FixtureRequest) -> Cache:
    if request.param == "valkey":
        return ValkeyCache(sync_cache)
    return NeverHitCache()


@pytest.fixture
def valkey_cache() -> ValkeyCache:
    return ValkeyCache(sync_cache)


def test_unwritten_keys_miss(any_cache: Cache):
    assert any_cache.get(VALUE) is None
    assert any_cache.get_ids(IDS) is None
    assert any_cache.get_ids(IDS, 0, 10) is None


def test_never_hit_misses_after_a_write():
    cache = NeverHitCache()

    cache.put(VALUE, {"a": [1]}, ttl=TTL)
    cache.put_ids(IDS, [3, 2, 1], ttl=TTL)

    assert cache.get(VALUE) is None
    assert cache.get_ids(IDS) is None


def test_valkey_round_trips_values_and_ids(valkey_cache: ValkeyCache):
    valkey_cache.put(VALUE, {"a": [1]}, ttl=TTL)
    valkey_cache.put_ids(IDS, [5, 4, 3, 2], ttl=TTL)

    assert valkey_cache.get(VALUE) == {"a": [1]}
    assert valkey_cache.get_ids(IDS) == IdPage([5, 4, 3, 2], 4)
    assert valkey_cache.get_ids(IDS, 1, 2) == IdPage([4, 3], 4)
    assert valkey_cache.get_ids(IDS, 2) == IdPage([3, 2], 4)
    assert valkey_cache.get_ids(IDS, 9, 2) == IdPage([], 4)
    assert 0 < sync_cache.ttl(VALUE.key) <= TTL
    assert 0 < sync_cache.ttl(IDS.key) <= TTL


def test_valkey_replaces_an_id_list(valkey_cache: ValkeyCache):
    valkey_cache.put_ids(IDS, [1, 2], ttl=TTL)
    valkey_cache.put_ids(IDS, [3], ttl=TTL)

    assert valkey_cache.get_ids(IDS) == IdPage([3], 1)


def test_valkey_does_not_store_an_empty_id_list(valkey_cache: ValkeyCache):
    valkey_cache.put_ids(IDS, [], ttl=TTL, version=CURRENT)

    assert valkey_cache.get_ids(IDS) is None
    assert sync_cache.smembers("t:keys:v0") == set()


def test_valkey_indexes_versioned_writes(valkey_cache: ValkeyCache):
    valkey_cache.put(VALUE, {}, ttl=TTL, version=CURRENT)
    valkey_cache.put_ids(IDS, [1], ttl=TTL, version=CURRENT)

    members = {as_text(m) for m in sync_cache.smembers("t:keys:v0")}
    assert members == {VALUE.key, IDS.key}
    assert 0 < sync_cache.ttl("t:keys:v0") <= TTL


def test_valkey_drops_a_write_built_from_a_stale_version(valkey_cache: ValkeyCache):
    sync_cache.set("t:ver", "9")

    valkey_cache.put(VALUE, {}, ttl=TTL, version=STALE)
    valkey_cache.put_ids(IDS, [1], ttl=TTL, version=STALE)

    assert not sync_cache.exists(VALUE.key)
    assert not sync_cache.exists(IDS.key)
    assert sync_cache.smembers("t:keys:v8") == set()
