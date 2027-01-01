# The gallery cache, and why not to lean on it

## The rule

Make the uncached request fast enough to ship by itself. A cache may then make it faster, but it must not be what makes it acceptable.

RomM is self-hosted. Every instance has its own library, hardware and users, and normal use works against the cache:

| What someone does | What happens to the gallery cache                            |
| ----------------- | ------------------------------------------------------------ |
| Searches, filters | Not used for the list of games, which is computed live       |
| Changes the sort  | Misses, the first time that user opens that sort             |
| Plays a game      | Misses on sorts by that user's own data, such as last played |
| Edits a game      | Cleared for everyone                                         |
| Hides a game      | Cleared for everyone                                         |
| Scans, deletes    | Cleared for everyone                                         |
| Upgrades RomM     | Misses, because the version is part of every key             |

Entries are also per user, because hidden games, age limits and picked versions differ between users. One user's visit never warms the gallery for another.

A hit therefore needs one user to reopen the whole library, or a single platform with versions grouped, in a sort they already opened, on a library nobody has changed since.

On a 100,000-game library, opening the gallery took 934 ms with the cache off and 84 ms on a hit (one development machine, January 2027). On a 10,000-game library it took 136 ms and 62 ms. Treat the first number as the real one.

## Before adding or widening a cache

1. Time the request uncached, and try to fix the query first. See [`database.md`](database.md).
2. Say who gets a hit, and how often, given the table above.
3. List every write that makes the entry wrong, and clear it on each one.
4. Put the uncached timing in the PR, next to the cached one.

## How it works

The code is in `handler/cache/`. `base.py` is the whole interface:

- `cache.open()` returns a snapshot, with `get`, `put`, `get_ids` and `put_ids`.
- `cache.clear()` drops everything in that cache.

Open the snapshot before running the query, and save through the same snapshot. If the cache was cleared while the query ran, the save is dropped, so an outdated answer can't land in a cleared cache.

```python
snapshot = gallery_cache.open()
cached = snapshot.get(key)
if cached is None:
    cached = run_the_query()
    snapshot.put(key, cached)
```

Each cache decides how to detect a clear. `ValkeyCache` uses a version counter that callers never see. RomM runs several processes, so a cache held in one process's memory would miss a clear made in another.

`gallery_cache` in `handler/cache/__init__.py` holds the gallery's filter values, letter index and ordered id list. The handler clears it through `invalidate_filter_values_cache()`.

## Measuring without it

In `handler/cache/__init__.py`, set `gallery_cache` to `NeverHitCache()` instead of `ValkeyCache(...)`, and restart RomM. Every lookup misses and nothing is stored. Clears do nothing either, so if you changed the library while the cache was off, clear it after switching back.
