import random
from typing import Any

from tools.seeding.catalog.facts import extra_rng, sample_length
from tools.seeding.catalog.pools import (
    IGDB_PLATFORMS,
    IGDB_PLAYER_PERSPECTIVES,
    IGDB_THEMES,
    KEYWORDS,
    SS_MEDIA_KINDS,
    SS_PATH_KINDS,
)
from tools.seeding.catalog.titles import (
    KANA,
    has_script,
    make_title,
    regional_titles,
    slugify,
)
from tools.seeding.chance import rand_hex


def _cover_url(rng: random.Random) -> str:
    return (
        f"https://images.igdb.com/igdb/image/upload/t_cover_big/{rand_hex(rng, 6)}.jpg"
    )


def _similar_game(rng: random.Random) -> dict[str, Any]:
    game_id, name = rng.randint(1, 300000), make_title(rng)
    make_title(rng)  # Discarded, to keep the main stream aligned for a given --seed.
    return {
        "id": game_id,
        "name": name,
        "slug": slugify(name),
        "type": "similar",
        "cover_url": _cover_url(rng),
    }


def _similar_games(rng: random.Random, more: random.Random) -> list[dict[str, Any]]:
    games = [_similar_game(rng) for _ in range(rng.randint(0, 4))]
    # Every measured IGDB match had ten.
    return games + [_similar_game(more) for _ in range(10 - len(games))]


def _alternative_names(more: random.Random, f: dict[str, Any], shape: str) -> list[str]:
    names = regional_titles(more, f)
    if shape.startswith("ss."):
        # ScreenScraper lists the Japanese name early and spaces its colons.
        japanese = [name for name in names if has_script(name, KANA)]
        names = japanese[:1] + [name.replace(": ", " : ") for name in names]
        names += [name.replace(": ", " - ") for name in names if ": " in name]
    # Every provider knows a popular game by many names, so they share its quantile.
    popularity = extra_rng(f, "popularity").random()
    return list(dict.fromkeys(names))[: sample_length(more, shape, popularity)]


def build_igdb_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    more = extra_rng(f, "igdb")
    return {
        "total_rating": str(f["rating"]),
        "total_rating_count": more.randint(1, 1000),
        "aggregated_rating": str(round(f["rating"] - rng.uniform(0, 8), 2)),
        "first_release_date": f["release_ts"],
        "youtube_video_id": rand_hex(rng, 6),
        "genres": f["genres"],
        "keywords": more.sample(KEYWORDS, sample_length(more, "igdb.keywords")),
        "themes": more.sample(IGDB_THEMES, more.randint(0, 3)),
        "player_perspectives": more.sample(
            IGDB_PLAYER_PERSPECTIVES, more.randint(1, 2)
        ),
        "franchises": f["franchises"],
        "alternative_names": _alternative_names(more, f, "igdb.alternative_names"),
        "collections": [f["franchises"][0]] if f["franchises"] else [],
        "companies": f["companies"],
        "publishers": f["companies"][-1:],
        "developers": f["companies"][:1],
        "game_modes": f["game_modes"],
        "age_ratings": [
            {
                "rating": r.split(":")[1],
                "category": r.split(":")[0],
                "rating_cover_url": "",
            }
            for r in f["age_ratings"]
        ],
        "platforms": more.sample(IGDB_PLATFORMS, sample_length(more, "igdb.platforms")),
        "multiplayer_modes": [],
        "player_count": f["player_count"],
        "expansions": [],
        "dlcs": [],
        "remasters": [],
        "remakes": [],
        "expanded_games": [],
        "ports": [],
        "similar_games": _similar_games(rng, more),
    }


def build_moby_metadata(
    rng: random.Random, f: dict[str, Any], platform: dict[str, Any]
) -> dict[str, Any]:
    return {
        "moby_score": str(round(f["rating"] / 10, 1)),
        "genres": f["genres"],
        "alternate_titles": [f["title"].split(":")[0]],
        "platforms": (
            [{"moby_id": platform["moby_id"], "name": platform["name"]}]
            if platform.get("moby_id")
            else []
        ),
    }


def build_ss_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    more = extra_rng(f, "ss")
    game_id, system_id = rng.randint(1, 999999), rng.randint(1, 999999)
    media_url = (
        "https://neoclone.screenscraper.fr/api2/mediaJeu.php?softname=romm"
        f"&systemeid={system_id}&jeuid={game_id}&media="
    )
    return {
        **{f"{kind}_url": f"{media_url}{kind}(wor)" for kind in SS_MEDIA_KINDS},
        **dict.fromkeys(f"{kind}_path" for kind in SS_PATH_KINDS),
        "physical_disc": 1,
        "physical_extra_discs": [],
        "ss_score": str(round(f["rating"] / 10, 1)),
        "first_release_date": f["release_ts"],
        "alternative_names": _alternative_names(more, f, "ss.alternative_names"),
        "age_ratings": [
            {"rating": r.split(":")[1], "category": r.split(":")[0]}
            for r in f["age_ratings"]
        ],
        "companies": f["companies"],
        "publishers": f["companies"][-1:],
        "developers": f["companies"][:1],
        "franchises": f["franchises"],
        "game_modes": f["game_modes"],
        "genres": f["genres"],
        "player_count": f["player_count"],
    }


def build_ra_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    n = rng.randint(0, 12)
    num_distinct_players = rng.randint(1, 50000)
    achievements = []
    for i in range(n):
        badge = str(rng.randint(10000, 99999))
        num_awarded = rng.randint(0, num_distinct_players)
        achievements.append(
            {
                "ra_id": rng.randint(1, 500000),
                "title": f"{rng.choice(['First', 'Master', 'Hidden', 'Speed', 'No Damage'])} {rng.choice(['Blood', 'Run', 'Clear', 'Strike', 'Trophy'])}",
                "description": "Complete a hidden in-game objective.",
                "points": rng.choice([1, 2, 3, 5, 10, 25, 50, 100]),
                "num_awarded": num_awarded,
                "num_awarded_hardcore": rng.randint(0, num_awarded),
                "badge_id": badge,
                "badge_url_lock": f"https://media.retroachievements.org/Badge/{badge}_lock.png",
                "badge_path_lock": "",
                "badge_url": f"https://media.retroachievements.org/Badge/{badge}.png",
                "badge_path": "",
                "display_order": i,
                "type": rng.choice(["progression", "win_condition", "missable", ""]),
            }
        )
    return {
        "first_release_date": f["release_ts"],
        "genres": f["genres"][:1],
        "companies": f["companies"],
        "achievements": achievements,
        "num_distinct_players": num_distinct_players,
    }


def build_launchbox_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    return {
        "first_release_date": f["release_ts"],
        "max_players": f["max_players"],
        "release_type": "Released",
        "cooperative": f["max_players"] > 1 and rng.random() < 0.5,
        "youtube_video_id": rand_hex(rng, 6),
        "community_rating": round(f["rating"] / 10, 1),
        "community_rating_count": rng.randint(0, 5000),
        "wikipedia_url": f"https://en.wikipedia.org/wiki/{f['slug'].replace('-', '_')}",
        "esrb": f["age_ratings"][0].split(":")[1] if f["age_ratings"] else "",
        "genres": f["genres"],
        "companies": f["companies"],
        "images": [
            {"url": _cover_url(rng), "type": "Box - Front", "region": f["region"]}
        ],
    }


def build_hasheous_metadata(rng: random.Random) -> dict[str, Any]:
    return {
        "tosec_match": rng.random() < 0.3,
        "mame_arcade_match": rng.random() < 0.1,
        "mame_mess_match": rng.random() < 0.1,
        "nointro_match": rng.random() < 0.6,
        "redump_match": rng.random() < 0.4,
        "mame_redump_match": rng.random() < 0.1,
        "whdload_match": False,
        "ra_match": rng.random() < 0.3,
        "fbneo_match": rng.random() < 0.1,
        "puredos_match": False,
    }


def build_hltb_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    base = rng.randint(2, 60) * 3600
    return {
        "main_story": base,
        "main_story_count": rng.randint(10, 8000),
        "main_plus_extra": int(base * 1.5),
        "main_plus_extra_count": rng.randint(10, 5000),
        "completionist": int(base * 2.5),
        "completionist_count": rng.randint(5, 3000),
        "all_styles": int(base * 1.7),
        "all_styles_count": rng.randint(20, 10000),
        "release_year": f["year"],
        "review_score": int(f["rating"]),
        "review_count": rng.randint(0, 2000),
    }


def build_flashpoint_metadata(rng: random.Random, f: dict[str, Any]) -> dict[str, Any]:
    return {
        "franchises": f["franchises"],
        "companies": f["companies"],
        "source": None,
        "genres": f["genres"],
        "first_release_date": str(f["release_ts"]),
        "game_modes": f["game_modes"],
        "status": rng.choice(["Playable", "Partial", "Hacked"]),
        "version": "1.0",
        "language": f["languages"][0],
        "notes": None,
    }
