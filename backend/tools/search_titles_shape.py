"""Compare seeded search title lengths and script coverage with a real library."""

# Usage (from backend/): PYTHONPATH=. uv run python tools/search_titles_shape.py [games] [seed]
import os
import random
import sys

# The seeder builds its database engine on import, and that needs credentials,
# though this script never connects.
os.environ.setdefault("DB_USER", "offline")
os.environ.setdefault("DB_PASSWD", "offline")

from tools.seeding.catalog.facts import make_facts  # noqa: E402
from tools.seeding.catalog.metadata import (  # noqa: E402
    build_igdb_metadata,
    build_moby_metadata,
    build_ss_metadata,
)
from tools.seeding.catalog.titles import (  # noqa: E402
    HANGUL_SYLLABLES,
    KANA,
    has_script,
)
from tools.seeding.library.platforms import build_platform_pool  # noqa: E402

from models.rom import compute_search_titles  # noqa: E402

# One 39,657-ROM library on 5.4.1, without file names (rommapp/romm#5880).
REAL = {
    "average": 75,
    "over 300": 891 / 39657,
    "over 450": 126 / 39657,
    "over 600": 33 / 39657,
}
# The seeder's provider presence rates.
PRESENCE = (("igdb_metadata", 0.72), ("moby_metadata", 0.45), ("ss_metadata", 0.55))


def main() -> None:
    games = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
    rng = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1337)  # nosec B311
    # Drawn apart from `rng`, so the facts follow the seeder's for the same seed.
    presence = random.Random(0)  # nosec B311
    platforms = build_platform_pool()
    lengths: list[int] = []
    kana = hangul = 0
    for _ in range(games):
        platform = rng.choice(platforms)
        f = make_facts(rng, platform)
        metadata = {
            "igdb_metadata": build_igdb_metadata(rng, f),
            "moby_metadata": build_moby_metadata(rng, f, platform),
            "ss_metadata": build_ss_metadata(rng, f),
        }
        for column, share in PRESENCE:
            if presence.random() >= share:
                metadata[column] = {}
        value = compute_search_titles(f["title"], metadata)
        lengths.append(len(value))
        kana += has_script(value, KANA)
        hangul += has_script(value, HANGUL_SYLLABLES)

    print(f"{games} games, name and aliases folded, file names left out")
    print(f"{'':12} {'seed':>10} {'real':>10}")
    print(f"{'average':12} {sum(lengths) / games:10.0f} {REAL['average']:10.0f}")
    for limit in (300, 450, 600):
        share = sum(n > limit for n in lengths) / games
        real = REAL[f"over {limit}"]
        print(f"{'over ' + str(limit):12} {share:10.2%} {real:10.2%}")
    print(f"longest: {max(lengths)} characters")
    print(f"games with kana: {kana / games:.1%}, with hangul: {hangul / games:.1%}")


if __name__ == "__main__":
    main()
