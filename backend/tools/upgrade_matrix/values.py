"""Invented, deliberately untidy values shaped like what old RomM releases stored."""

import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

# A JSON `null` literal, which SQLAlchemy wrote for an attribute set to None.
JSON_NULL = sa.JSON.NULL

FIRST_WORDS = (
    "Zorblat", "Mossgate", "Quillon", "Tarnfell", "Vexley", "Brindle", "Ouroka",
    "Pellworm", "Skarrow", "Dunnock", "Fennimore", "Gravelot", "Hexaway", "Ibbenrock",
)  # fmt: skip
SECOND_WORDS = (
    "Quest", "Racer", "Tactics", "Saga", "Panic", "Odyssey", "Brigade", "Puzzle",
    "Kart", "Chronicle", "Arena", "Mystery", "Pinball", "Golf",
)  # fmt: skip
# Characters that break naive quoting, regexes, paths, bind parameters or a narrow charset.
AWKWARD_TITLES = (
    "Ærøskøbing Racer",
    "Pokkémion Café",
    "星のかけら大冒険",
    "Мосгейт: Возвращение",
    "Pixel 🐉 Dragon 🎮",
    "100% Arcade :deluxe",
    "C++ Racer (Beta) [v1.0]",
    'It\'s a "Quoted" Game\\Path',
    "Game & Watchful #7?",
    "Half/Slash Heroes",
    "a_b%c Underscore",
    "e\u0301clair (decomposed)",
    "The " + "Very " * 60 + "Long Title",
    "null",
    "0",
)
REGIONS = ("USA", "Europe", "Japan", "World", "Brazil", "Korea")
LANGUAGES = ("English", "French", "German", "Japanese", "Spanish")
GENRES = (
    "Platform",
    "Role-playing (RPG)",
    "Shooter",
    "Hack and slash/Beat 'em up",
    "Puzzle",
)
FRANCHISES = ("Zorblat", "Mossgate Universe", "Tarnfell & Sons", "Ærø")
COMPANIES = ("Brindle Soft", "K. Quillon Ltd.", "Pellworm Games, Inc.", "株式会社モス")
GAME_MODES = ("Single player", "Multiplayer", "Co-operative", "Split screen")
EMULATORS = ("mupen64plus", "snes9x", "mgba", "pcsx_rearmed", "RetroArch Snes9x")
# (IGDB id, slug before the 4.1 renames, slug after, name, usual folder, extensions)
PLATFORMS = (
    (4, "n64", "n64", "Nintendo 64", "n64", ("z64", "n64", "zip")),
    (19, "snes", "snes", "Super Nintendo Entertainment System", "snes", ("sfc", "smc", "zip")),
    (24, "gba", "gba", "Game Boy Advance", "GBA", ("gba", "7z")),
    (33, "gb", "gb", "Game Boy", "gb", ("gb", "zip")),
    (29, "genesis-slash-megadrive", "genesis", "Sega Mega Drive/Genesis", "genesis", ("md", "bin")),
    (29, "genesis-slash-megadrive", "genesis", "Sega Mega Drive/Genesis", "megadrive", ("md", "gen")),
    (7, "ps", "psx", "PlayStation", "ps", ("chd", "cue", "m3u")),
    (21, "ngc", "ngc", "Nintendo GameCube", "gamecube", ("iso", "rvz")),
    (52, "arcade", "arcade", "Arcade", "arcade", ("zip",)),
    (130, "switch", "switch", "Nintendo Switch", "switch", ("nsp", "xci")),
    (6, "win", "win", "PC (Microsoft Windows)", "win", ("zip", "7z", "exe")),
    (26, "zxs", "zxs", "ZX Spectrum", "zx spectrum", ("tap", "z80")),
    # RomM knows no such platform, so the folder name was all it had.
    (None, "my-homebrew stuff", "my-homebrew stuff", "My Homebrew Stuff", "My-Homebrew Stuff", ("bin",)),
    (None, "cps2", "cps2", "cps2", "cps2", ("zip",)),
)  # fmt: skip


class Values:
    """Seeded generator of single column values."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)  # nosec B311

    def chance(self, probability: float) -> bool:
        return self.rng.random() < probability

    def some(self, pool: tuple[Any, ...], most: int = 3) -> list[Any]:
        return self.rng.sample(pool, self.rng.randint(0, min(most, len(pool))))

    def pick(self, *pool: Any) -> Any:
        return self.rng.choice(pool)

    def hex(self, length: int) -> str:
        return f"{self.rng.getrandbits(length * 4):0{length}x}"

    def uuid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def when(self, start_year: int = 2023) -> datetime:
        start = datetime(start_year, 1, 1, tzinfo=UTC)
        return start + timedelta(seconds=self.rng.randint(0, 3 * 365 * 86400))

    def title(self) -> str:
        if self.chance(0.12):
            return str(self.rng.choice(AWKWARD_TITLES))
        words = [self.rng.choice(FIRST_WORDS), self.rng.choice(SECOND_WORDS)]
        if self.chance(0.4):
            words.append(self.pick("II", "3", "64", "2000", "- Redux", "DX"))
        if self.chance(0.15):
            words.insert(0, "The")
        return " ".join(words)

    # -- provider metadata -------------------------------------------------

    def metadata(self, full: dict[str, Any], has_id: bool) -> Any:
        """Provider JSON as it really sits in the column: whole, partial, empty or null."""
        if not has_id:
            return self.rng.choices([{}, None, JSON_NULL], [6, 3, 1])[0]
        if self.chance(0.05):
            return self.pick({}, JSON_NULL, None)
        # Rows written by an older release lack the keys added since.
        for key in list(full):
            if self.chance(0.12):
                del full[key]
            elif not isinstance(full[key], list) and self.chance(0.06):
                full[key] = None
        return full

    def rating(self) -> str:
        return self.pick("0.0", "87.42", "100.0", "7", "", "None", "63.5")

    def release(self) -> int | None:
        return self.pick(None, 0, -157766400, 662688000, 852076800, 1700000000)

    def _related(self, kind: str) -> list[dict[str, Any]]:
        return [
            {
                "id": self.rng.randint(1, 300000),
                "name": self.title(),
                "slug": f"related-{self.hex(6)}",
                "type": kind,
                "cover_url": self.pick(
                    "", f"//images.example/t_thumb/{self.hex(8)}.jpg"
                ),
            }
            for _ in range(self.rng.randint(0, 3))
        ]

    def igdb(self, has_id: bool) -> Any:
        data: dict[str, Any] = {
            "total_rating": self.rating(),
            "aggregated_rating": self.rating(),
            "first_release_date": self.release(),
            "youtube_video_id": self.pick(None, self.hex(11)),
            "genres": self.some(GENRES),
            "franchises": self.some(FRANCHISES),
            "alternative_names": [self.title() for _ in range(self.rng.randint(0, 3))],
            "collections": self.some(FRANCHISES),
            "companies": [
                *self.some(COMPANIES),
                *([None] if self.chance(0.05) else []),
            ],
            "game_modes": self.some(GAME_MODES),
            "age_ratings": [
                {"rating": r, "category": c, "rating_cover_url": ""}
                for r, c in self.some(
                    (("E10+", "ESRB"), ("Three", "PEGI"), ("CERO_A", "CERO"))
                )
            ],
            "platforms": [{"igdb_id": 4, "name": "Nintendo 64"}],
            "multiplayer_modes": [],
            "player_count": self.pick("1", "1-4", "1-2"),
        }
        for key, kind in (
            ("expansions", "expansion"), ("dlcs", "dlc"), ("remasters", "remaster"),
            ("remakes", "remake"), ("expanded_games", "expanded"), ("ports", "port"),
            ("similar_games", "similar"),
        ):  # fmt: skip
            data[key] = self._related(kind)
        return self.metadata(data, has_id)

    def moby(self, has_id: bool) -> Any:
        data = {
            "moby_score": self.pick("", "7.8", "None", "0.0"),
            "genres": self.some(GENRES),
            "alternate_titles": [self.title()],
            "platforms": [{"moby_id": 9, "name": "Nintendo 64"}],
        }
        return self.metadata(data, has_id)

    def ss(self, has_id: bool) -> Any:
        data = {
            "ss_score": self.pick("", "8.5", "10.0", "0.0"),
            "first_release_date": self.release(),
            "alternative_names": [self.title()],
            "companies": self.some(COMPANIES),
            "franchises": self.some(FRANCHISES),
            "game_modes": self.some(("1 Player", "2 Players", "Coop")),
            "genres": self.some(GENRES),
            "age_ratings": self.pick([], [{"rating": "12", "category": "PEGI"}]),
            "player_count": self.pick("1", "1-2", None),
            "box3d_url": self.pick(None, "https://media.example/box3d.png"),
        }
        return self.metadata(data, has_id)

    def ra(self, has_id: bool) -> Any:
        achievements = [
            {
                "ra_id": self.rng.randint(1, 500000),
                "title": self.title(),
                "description": self.pick("Beat level 1", "", None),
                "points": self.pick(0, 5, 25),
                "num_awarded": self.rng.randint(0, 9999),
                "num_awarded_hardcore": self.rng.randint(0, 999),
                "badge_id": self.hex(5),
                "badge_url": None,
                "badge_path": None,
                "display_order": index,
                "type": self.pick(None, "progression", "win_condition"),
            }
            for index in range(self.rng.randint(0, 6))
        ]
        data = {
            "first_release_date": self.release(),
            "genres": self.some(GENRES, 1),
            "companies": self.some(COMPANIES, 2),
            "achievements": achievements,
        }
        return self.metadata(data, has_id)

    def launchbox(self, has_id: bool) -> Any:
        data = {
            "first_release_date": self.release(),
            "max_players": self.pick(0, 1, 4, 32),
            "release_type": self.pick("Released", "Homebrew", ""),
            "cooperative": self.pick(True, False),
            "youtube_video_id": self.pick("", self.hex(11)),
            "community_rating": self.pick(0.0, 3.87, 4.5),
            "community_rating_count": self.rng.randint(0, 400),
            "wikipedia_url": "",
            "esrb": self.pick("E - Everyone", "Not Rated", "", "M - Mature 17+"),
            "genres": self.some(GENRES),
            "companies": self.some(COMPANIES),
            "images": [
                {
                    "url": "https://media.example/a.png",
                    "type": "Box - Front",
                    "region": "",
                }
            ],
        }
        return self.metadata(data, has_id)

    def hasheous(self, has_id: bool) -> Any:
        keys = (
            "tosec",
            "mame_arcade",
            "mame_mess",
            "nointro",
            "redump",
            "whdload",
            "ra",
            "fbneo",
        )
        return self.metadata({f"{k}_match": self.chance(0.3) for k in keys}, has_id)

    def hltb(self, has_id: bool) -> Any:
        data = {
            "main_story": self.pick(0, 36000, 5400),
            "main_story_count": 12,
            "main_plus_extra": 40000,
            "completionist": 90000,
            "all_styles": 41000,
            "release_year": self.pick(0, 1998),
            "review_score": self.pick(0, 82),
            "popularity": 3,
        }
        return self.metadata(data, has_id)

    def flashpoint(self, has_id: bool) -> Any:
        data = {
            "franchises": self.some(FRANCHISES, 1),
            "companies": self.some(COMPANIES, 1),
            "source": self.pick(None, "https://games.example"),
            "genres": self.some(GENRES),
            "first_release_date": self.pick("2004-05-11", "", "2004", "1084233600"),
            "game_modes": self.some(GAME_MODES, 1),
            "status": "Playable",
            "version": "",
            "language": "en",
            "notes": self.pick(None, "Press\nany key"),
        }
        return self.metadata(data, has_id)

    def gamelist(self, has_id: bool) -> Any:
        data = {
            "rating": self.pick(0.8, 0, None, 1.0),
            "first_release_date": self.pick(
                "19960623T000000", "", "00000000T000000", None
            ),
            "companies": self.pick(None, self.some(COMPANIES, 2)),
            "franchises": self.pick(None, self.some(FRANCHISES, 1)),
            "genres": self.pick(None, self.some(GENRES, 1)),
            "player_count": self.pick("1-4", "1", ""),
            "md5_hash": self.pick(None, self.hex(32)),
            "box2d_url": None,
        }
        return self.metadata(data, has_id)

    def manual(self) -> Any:
        data = {
            "genres": self.some(GENRES),
            "franchises": [],
            "companies": self.some(COMPANIES),
            "game_modes": self.some(GAME_MODES),
            "age_ratings": self.pick([], ["T"]),
            "first_release_date": self.pick(None, 852076800000),
        }
        return self.metadata(data, self.chance(0.15))

    def steam(self, has_id: bool) -> Any:
        data = {
            "total_rating": "88",
            "first_release_date": 1200000000,
            "genres": self.some(GENRES),
            "publishers": self.some(COMPANIES, 1),
            "developers": self.some(COMPANIES, 1),
            "required_age": self.pick(0, 17),
        }
        return self.metadata(data, has_id)

    def scene(self, has_id: bool) -> Any:
        data = {
            "types": ["Demo"],
            "groups": self.some(COMPANIES, 1),
            "platforms": ["ZX Spectrum"],
            "party": None,
            "first_release_date": 852076800,
            "genres": ["Demo"],
        }
        return self.metadata(data, has_id)

    def ra_progression(self, ra_ids: list[int]) -> dict[str, Any]:
        results = [
            {
                "rom_ra_id": ra_id,
                "max_possible": 40,
                "num_awarded": 3,
                "num_awarded_hardcore": 0,
                "earned_achievements": [
                    {"id": "250336", "date": "2024-02-01 10:00:00"}
                ],
            }
            for ra_id in ra_ids
        ]
        return {"total": len(results), "results": results}

    def markdown(self) -> str:
        return self.pick(
            "",
            "Beat the **final boss** 🐲 on\r\nhard mode",
            "- [ ] finish\n- [x] start",
            "ノート: 100% 'quoted' \"twice\" \\ back",
            "lorem ipsum " * 2500,
        )
