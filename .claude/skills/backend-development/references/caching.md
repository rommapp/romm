# The gallery cache, and why not to lean on it

## The rule

Make the uncached request fast enough to ship by itself. A cache may then make it faster, but it must not be what makes it acceptable.

RomM is self-hosted. Every instance has its own library, hardware and users, and normal use works against the cache:

| What someone does | What happens to the gallery cache                           |
| ----------------- | ----------------------------------------------------------- |
| Searches, filters | Not used. The gallery is computed live                      |
| Changes the sort  | Misses, the first time that user opens that sort            |
| Plays a game      | Misses on that user's play-based sorts, such as last played |
| Edits a game      | Cleared for everyone                                        |
| Hides a game      | Cleared for everyone                                        |
| Scans, deletes    | Cleared for everyone                                        |
| Upgrades RomM     | Misses, because the version is part of every key            |

Entries are also per user, because hidden games, age limits and picked versions differ between users. One user's visit never warms the gallery for another.

What is left is one user reopening a view they already opened, on a library nobody has touched since. That is worth having, but it is not a performance plan.

On a 100,000-game library, opening the gallery took 912 ms uncached and 171 ms cached (one development machine, January 2027). Treat the first number as the real one.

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

How a cache keeps that promise is its own business. `ValkeyCache` uses a version counter, and callers never see it. RomM runs several processes, so a cache held in one process's memory would miss a clear made in another.

`gallery_cache` in `handler/cache/__init__.py` holds the gallery's filter values, letter index and ordered id list. The handler clears it through `invalidate_filter_values_cache()`.

## Measuring without it

Set `gallery_cache` to `NeverHitCache()` instead of `ValkeyCache(...)`, and restart. Every lookup misses and nothing is stored. Clears do nothing either, so if you changed the library meanwhile, clear the cache after switching back.
