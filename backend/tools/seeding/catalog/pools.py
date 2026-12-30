from typing import get_type_hints

from adapters.services.igdb import IGDB_PLATFORM_LIST
from handler.metadata.ss_handler import SSMetadataMedia

GENRES = [
    "Action",
    "Adventure",
    "Role-playing (RPG)",
    "Shooter",
    "Platform",
    "Puzzle",
    "Racing",
    "Sport",
    "Strategy",
    "Fighting",
    "Simulator",
    "Arcade",
    "Indie",
    "Hack and slash/Beat 'em up",
    "Music",
    "Pinball",
    "Point-and-click",
    "Real Time Strategy (RTS)",
    "Tactical",
    "Card & Board Game",
]

COMPANIES = [
    "Nintendo",
    "Sega",
    "Capcom",
    "Konami",
    "Square Enix",
    "Bandai Namco",
    "Atari",
    "Sony Interactive Entertainment",
    "Electronic Arts",
    "Ubisoft",
    "Activision",
    "SNK",
    "Taito",
    "Hudson Soft",
    "Rare",
    "Naughty Dog",
    "Treasure",
    "Technos",
    "Irem",
    "Tecmo",
    "Data East",
    "Midway",
]

FRANCHISES = [
    "Super Mario",
    "The Legend of Zelda",
    "Final Fantasy",
    "Sonic the Hedgehog",
    "Mega Man",
    "Castlevania",
    "Metroid",
    "Street Fighter",
    "Dragon Quest",
    "Metal Gear",
    "Resident Evil",
    "Gran Turismo",
    "Tekken",
    "Contra",
    "Kirby",
    "Donkey Kong",
    "Fire Emblem",
    "Pokemon",
    "Bomberman",
]

GAME_MODES = [
    "Single player",
    "Multiplayer",
    "Co-operative",
    "Split screen",
    "Massively Multiplayer Online (MMO)",
    "Battle Royale",
]

AGE_RATINGS = [
    "ESRB:E",
    "ESRB:T",
    "ESRB:M",
    "PEGI:7",
    "PEGI:12",
    "PEGI:16",
    "PEGI:18",
    "CERO:A",
    "CERO:B",
    "CERO:C",
]

REGIONS = ["USA", "Europe", "Japan", "World", "Asia", "Korea", "Australia", "Brazil"]

LANGUAGES = ["en", "ja", "fr", "de", "es", "it", "pt", "nl", "ko", "zh"]

# A handful of well-known slug -> rom extension maps; everything else falls
# back to a generic pool weighted toward the platform's storage medium.
EXTENSIONS_BY_SLUG: dict[str, list[str]] = {
    "n64": ["z64", "n64", "v64"],
    "snes": ["sfc", "smc"],
    "nes": ["nes"],
    "gb": ["gb"],
    "gbc": ["gbc"],
    "gba": ["gba"],
    "nds": ["nds"],
    "3ds": ["3ds", "cia"],
    "genesis-slash-megadrive": ["md", "bin", "gen"],
    "sega-master-system-mark-iii": ["sms"],
    "gamegear": ["gg"],
    "psx": ["chd", "cue", "bin"],
    "ps2": ["chd", "iso"],
    "psp": ["iso", "cso"],
    "dc": ["chd", "gdi", "cdi"],
    "saturn": ["chd", "cue", "bin"],
    "segacd": ["chd", "cue", "bin"],
    "ngc": ["rvz", "iso"],
    "wii": ["rvz", "wbfs"],
    "arcade": ["zip"],
    "neogeoaes": ["zip"],
}

DISC_HINTS = ("ps", "dc", "saturn", "cd", "ngc", "wii", "psp", "3do", "cdi")

_KEYWORD_TOPICS = [
    "boss fight", "pixel art", "side-scrolling", "time limit", "power-ups",
    "high score", "save point", "password system", "multiple endings",
    "dungeon", "level selection", "unlockable content", "wall jump",
    "difficulty level", "invincibility", "secret area", "sequel", "spin-off",
]  # fmt: skip
_KEYWORD_QUALIFIERS = [
    "hidden", "timed", "optional", "scripted", "branching", "random", "classic",
    "late-game", "early-game", "co-op", "bonus", "final", "chained", "layered",
    "silent", "rare",
]  # fmt: skip
# Larger than the longest keyword list in `LIST_SHAPES`, so a draw without
# replacement can fill it with distinct values.
KEYWORDS = [
    *_KEYWORD_TOPICS,
    *(f"{q} {t}" for q in _KEYWORD_QUALIFIERS for t in _KEYWORD_TOPICS),
]
IGDB_THEMES = [
    "Action", "Fantasy", "Science fiction", "Horror", "Thriller", "Survival",
    "Historical", "Stealth", "Comedy", "Business", "Drama", "Non-fiction",
    "Sandbox", "Educational", "Kids", "Open world", "Warfare", "Party", "4X",
    "Mystery", "Romance",
]  # fmt: skip
IGDB_PLAYER_PERSPECTIVES = [
    "First person", "Third person", "Bird view / Isometric", "Side view",
    "Text", "Auditory", "Virtual Reality",
]  # fmt: skip
IGDB_PLATFORMS = [
    {"igdb_id": p["id"], "name": p["name"]} for p in IGDB_PLATFORM_LIST.values()
]

_SS_MEDIA_KEYS = get_type_hints(SSMetadataMedia)
SS_MEDIA_KINDS = tuple(
    key.removesuffix("_url") for key in _SS_MEDIA_KEYS if key.endswith("_url")
)
SS_PATH_KINDS = tuple(
    kind for kind in SS_MEDIA_KINDS if f"{kind}_path" in _SS_MEDIA_KEYS
)
