import random
from datetime import datetime, timezone
from typing import Any

from tools.seeding.catalog.pools import (
    AGE_RATINGS,
    COMPANIES,
    FRANCHISES,
    GAME_MODES,
    GENRES,
    LANGUAGES,
    REGIONS,
)
from tools.seeding.catalog.titles import make_title, slugify

# (least, p50, p90, p99, max) list lengths, measured 2026-11-17 on one
# 9,172-game library.
LIST_SHAPES: dict[str, tuple[int, int, int, int, int]] = {
    "igdb.alternative_names": (0, 2, 6, 11, 16),
    "igdb.keywords": (0, 5, 26, 80, 213),
    "igdb.platforms": (0, 2, 5, 10, 17),
    "ss.alternative_names": (0, 3, 4, 8, 12),
}


def sample_length(rng: random.Random, key: str, u: float | None = None) -> int:
    """A list length whose percentiles match `LIST_SHAPES[key]`, at quantile `u` if given."""
    least, p50, p90, p99, top = LIST_SHAPES[key]
    u = rng.random() if u is None else u
    if u < 0.5:
        return rng.randint(least, p50)
    if u < 0.9:
        return rng.randint(p50, p90)
    if u < 0.99:
        return rng.randint(p90, p99)
    return rng.randint(p99, top)


def extra_rng(f: dict[str, Any], provider: str) -> random.Random:
    """A per-game stream for one provider's metadata, so the main stream never shifts."""
    # Keyed on facts the main stream drew, so it follows `--seed` and siblings
    # (which copy those facts) get the same metadata.
    key = f"{provider}:{f['slug']}:{f['release_ts']}:{f['rating']}"
    return random.Random(key)  # nosec B311


def make_facts(rng: random.Random, platform: dict[str, Any]) -> dict[str, Any]:
    title = make_title(rng)
    year = rng.randint(1983, 2024)
    release_dt = datetime(
        year, rng.randint(1, 12), rng.randint(1, 28), tzinfo=timezone.utc
    )
    genres = rng.sample(GENRES, k=rng.randint(1, 3))
    companies = rng.sample(COMPANIES, k=rng.randint(1, 2))
    modes = rng.sample(GAME_MODES, k=rng.randint(1, 2))
    franchise = rng.choice(FRANCHISES) if rng.random() < 0.35 else None
    max_players = rng.choice([1, 1, 1, 2, 2, 4, 8])
    player_count = "1" if max_players == 1 else f"1-{max_players}"
    region = rng.choice(REGIONS)
    revision = f"Rev {rng.randint(1, 3)}" if rng.random() < 0.2 else None

    return {
        "title": title,
        "slug": slugify(title),
        "summary": (
            f"{title} is a {genres[0].lower()} game"
            + (f" in the {franchise} franchise" if franchise else "")
            + f", released in {year} by {companies[0]}."
        ),
        "year": year,
        "release_ts": int(release_dt.timestamp()),
        "genres": genres,
        "companies": companies,
        "game_modes": modes,
        "franchises": [franchise] if franchise else [],
        "age_ratings": rng.sample(AGE_RATINGS, k=rng.randint(1, 2)),
        "max_players": max_players,
        "player_count": player_count,
        "rating": round(rng.uniform(40, 98), 2),
        "region": region,
        "revision": revision,
        "languages": rng.sample(LANGUAGES, k=rng.randint(1, 4)),
    }
