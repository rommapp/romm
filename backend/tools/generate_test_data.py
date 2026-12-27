#!/usr/bin/env python3
"""Generate a large, prod-like RomM library for load and UI testing.

Builds platforms, users, devices, firmware, roms (with per-provider fake
metadata), rom files, tagged soundtracks, saves, states, screenshots, notes,
play stats, collections and sync data, then bulk-inserts everything.

Run from the backend directory:

    uv run tools/generate_test_data.py --roms 100000
    uv run tools/generate_test_data.py --roms 2000 --image-fidelity 2   # real cover sizes, debug art
    uv run tools/generate_test_data.py --roms 500 --image-fidelity 3    # real file weights too

The script talks straight to the database configured by the usual env vars
(DB_HOST, DB_NAME, ...). It assigns primary keys explicitly so foreign keys
can be wired without round-trips, which keeps it fast at six-figure scale.
This is a TEST tool: point it at a throwaway/dev database, not production.
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Final, get_type_hints

# Allow running as `python3 tools/generate_test_data.py` from backend/.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from redis.exceptions import RedisError  # noqa: E402
from sqlalchemy import Connection, event, insert  # noqa: E402
from sqlalchemy.engine.interfaces import DBAPIConnection  # noqa: E402
from sqlalchemy.pool import ConnectionPoolEntry  # noqa: E402
from tools.seed_images import (  # noqa: E402
    RomCaption,
    RomImageJob,
    draw_rom_images,
    plan_rom_images,
    rom_fidelity,
)

from adapters.services.igdb import IGDB_PLATFORM_LIST  # noqa: E402
from config import RESOURCES_BASE_PATH  # noqa: E402
from handler.database import db_rom_handler  # noqa: E402
from handler.database.base_handler import sync_engine  # noqa: E402
from handler.metadata.moby_handler import MOBYGAMES_PLATFORM_LIST  # noqa: E402
from handler.metadata.ss_handler import (  # noqa: E402
    SCREENSAVER_PLATFORM_LIST,
    SSMetadataMedia,
)
from handler.recommendation import invalidate_all_cached_feeds  # noqa: E402
from models.assets import Save, Screenshot, State  # noqa: E402
from models.base import BaseModel, compute_file_name_parts  # noqa: E402
from models.client_token import ClientToken  # noqa: E402
from models.collection import (  # noqa: E402
    Collection,
    CollectionRom,
    SmartCollection,
)
from models.device import Device, SyncMode  # noqa: E402
from models.device_save_sync import DeviceSaveSync  # noqa: E402
from models.firmware import Firmware  # noqa: E402
from models.platform import Platform  # noqa: E402
from models.play_session import PlaySession  # noqa: E402

# NOTE: `roms_metadata` and `sibling_roms` are DB VIEWS, not tables: the
# aggregated metadata and sibling links are derived from each rom's provider
# columns, so we populate those columns instead of inserting into the views
# (and rebuild `rom_sibling_groups` once the ROMs are in).
# `roms_facets` is a real table, but triggers on `roms` fill it in.
from models.rom import (  # noqa: E402
    Rom,
    RomFile,
    RomFileCategory,
    RomNote,
    RomUser,
    RomUserStatus,
    TrackMeta,
    compute_derived_columns,
    compute_full_path_hash,
    compute_name_sort_key,
)
from models.sync_session import SyncSession, SyncSessionStatus  # noqa: E402
from models.user import Role, User  # noqa: E402
from utils.database import is_postgresql, is_sqlite  # noqa: E402

# ---------------------------------------------------------------------------
# Static data pools used to fabricate believable metadata.
# ---------------------------------------------------------------------------

# Soundtrack tags. Track titles are generic enough to sit under any game;
# composers are fabricated so no real person is attributed to fake data.
TRACK_TITLES = [
    "Title Screen",
    "Opening",
    "Main Theme",
    "Overworld",
    "Field",
    "Town",
    "Cave",
    "Underwater",
    "Battle",
    "Boss Battle",
    "Final Boss",
    "Victory",
    "Game Over",
    "Shop",
    "Character Select",
    "Stage 1",
    "Stage 2",
    "Stage 3",
    "Credits",
    "Ending",
]

COMPOSERS = [
    "A. Brightwater",
    "H. Vance",
    "K. Solberg",
    "M. Ferreira",
    "N. Okabe",
    "R. Lindqvist",
    "S. Delacroix",
    "T. Mbeki",
    "V. Antonov",
    "Y. Castellanos",
]

TRACK_GENRES = [
    "Chiptune",
    "Orchestral",
    "Ambient",
    "Rock",
    "Jazz",
    "Electronic",
    "Synthwave",
]

TITLE_PREFIXES = [
    "Super",
    "Legend of",
    "Final",
    "Dark",
    "Cosmic",
    "Shadow",
    "Eternal",
    "Ultimate",
    "Mega",
    "Hyper",
    "Galactic",
    "Mystic",
    "Crimson",
    "Golden",
    "Silent",
    "Savage",
    "Phantom",
    "Turbo",
    "Neo",
    "Quantum",
    "Astral",
    "Iron",
    "Blazing",
    "Frozen",
    "Twilight",
    "Radiant",
    "Rogue",
    "Sacred",
]

TITLE_NOUNS = [
    "Quest",
    "Warriors",
    "Racing",
    "Fantasy",
    "Kingdom",
    "Empire",
    "Galaxy",
    "Dungeon",
    "Chronicles",
    "Legends",
    "Saga",
    "Adventure",
    "Heroes",
    "Force",
    "Strike",
    "Tactics",
    "Odyssey",
    "Realm",
    "Wars",
    "Brigade",
    "Hunters",
    "Conquest",
    "Frontier",
    "Eclipse",
    "Horizon",
    "Rampage",
    "Circuit",
    "Nightmare",
    "Paradise",
    "Inferno",
    "Crusade",
    "Arena",
    "Drifters",
    "Bass",
    "Puzzle",
]

TITLE_SUBTITLES = [
    "The Awakening",
    "Reborn",
    "Final Strike",
    "Lost Worlds",
    "New Dawn",
    "Bloodlines",
    "Revolution",
    "The Last Stand",
    "Ascension",
    "Origins",
    "Vengeance",
    "Eternal Night",
    "Broken Seal",
    "Rising Sun",
    "Cold War",
    "The Reckoning",
    "Shattered Dreams",
    "Wild Hunt",
    "Iron Throne",
]

SEQUEL_TAGS = ["", "", "", "II", "III", "IV", "2", "3", "64", "Advance", "DX"]

# Unicode blocks by code point, so checking a script needs no reading knowledge of it.
KANA = range(0x3040, 0x3100)  # Hiragana and Katakana
HANGUL_SYLLABLES = range(0xAC00, 0xD7A4)


def has_script(text: str, block: range) -> bool:
    return any(ord(c) in block for c in text)


# Each title word as Japanese (katakana) and Korean releases spell it.
TITLE_WORDS_JA_KO: dict[str, tuple[str, str]] = {
    "Super": ("スーパー", "슈퍼"), "Legend of": ("レジェンド・オブ", "레전드 오브"),
    "Final": ("ファイナル", "파이널"), "Dark": ("ダーク", "다크"),
    "Cosmic": ("コズミック", "코즈믹"), "Shadow": ("シャドウ", "섀도우"),
    "Eternal": ("エターナル", "이터널"), "Ultimate": ("アルティメット", "얼티밋"),
    "Mega": ("メガ", "메가"), "Hyper": ("ハイパー", "하이퍼"),
    "Galactic": ("ギャラクティック", "갤럭틱"), "Mystic": ("ミスティック", "미스틱"),
    "Crimson": ("クリムゾン", "크림슨"), "Golden": ("ゴールデン", "골든"),
    "Silent": ("サイレント", "사일런트"), "Savage": ("サベージ", "새비지"),
    "Phantom": ("ファントム", "팬텀"), "Turbo": ("ターボ", "터보"),
    "Neo": ("ネオ", "네오"), "Quantum": ("クォンタム", "퀀텀"),
    "Astral": ("アストラル", "아스트랄"), "Iron": ("アイアン", "아이언"),
    "Blazing": ("ブレイジング", "블레이징"), "Frozen": ("フローズン", "프로즌"),
    "Twilight": ("トワイライト", "트와일라잇"), "Radiant": ("レイディアント", "레이디언트"),
    "Rogue": ("ローグ", "로그"), "Sacred": ("セイクリッド", "세이크리드"),
    "Quest": ("クエスト", "퀘스트"), "Warriors": ("ウォリアーズ", "워리어즈"),
    "Racing": ("レーシング", "레이싱"), "Fantasy": ("ファンタジー", "판타지"),
    "Kingdom": ("キングダム", "킹덤"), "Empire": ("エンパイア", "엠파이어"),
    "Galaxy": ("ギャラクシー", "갤럭시"), "Dungeon": ("ダンジョン", "던전"),
    "Chronicles": ("クロニクル", "크로니클"), "Legends": ("レジェンズ", "레전드"),
    "Saga": ("サーガ", "사가"), "Adventure": ("アドベンチャー", "어드벤처"),
    "Heroes": ("ヒーローズ", "히어로즈"), "Force": ("フォース", "포스"),
    "Strike": ("ストライク", "스트라이크"), "Tactics": ("タクティクス", "택틱스"),
    "Odyssey": ("オデッセイ", "오디세이"), "Realm": ("レルム", "렐름"),
    "Wars": ("ウォーズ", "워즈"), "Brigade": ("ブリゲード", "브리게이드"),
    "Hunters": ("ハンターズ", "헌터즈"), "Conquest": ("コンクエスト", "컨퀘스트"),
    "Frontier": ("フロンティア", "프론티어"), "Eclipse": ("エクリプス", "이클립스"),
    "Horizon": ("ホライゾン", "호라이즌"), "Rampage": ("ランページ", "램페이지"),
    "Circuit": ("サーキット", "서킷"), "Nightmare": ("ナイトメア", "나이트메어"),
    "Paradise": ("パラダイス", "파라다이스"), "Inferno": ("インフェルノ", "인페르노"),
    "Crusade": ("クルセイド", "크루세이드"), "Arena": ("アリーナ", "아레나"),
    "Drifters": ("ドリフターズ", "드리프터즈"),
    "Bass": ("バス", "배스"), "Puzzle": ("パズル", "퍼즐"),
}  # fmt: skip

# Each subtitle as the regional releases translate it, in `SUBTITLE_LANGUAGES` order.
SUBTITLE_LANGUAGES = ("de", "fr", "es", "it", "pt", "ja", "ko")
SUBTITLE_TRANSLATIONS: dict[str, tuple[str, ...]] = {
    "The Awakening": ("Das Erwachen", "L'Éveil", "El Despertar", "Il Risveglio", "O Despertar", "目覚め", "각성"),
    "Reborn": ("Wiedergeboren", "Renaissance", "Renacido", "Rinascita", "Renascido", "リボーン", "리본"),
    "Final Strike": ("Der letzte Schlag", "L'Ultime Assaut", "El Golpe Final", "L'Ultimo Colpo", "O Golpe Final", "ファイナルストライク", "파이널 스트라이크"),
    "Lost Worlds": ("Verlorene Welten", "Mondes Perdus", "Mundos Perdidos", "Mondi Perduti", "Mundos Perdidos", "失われた世界", "잃어버린 세계"),
    "New Dawn": ("Neue Morgenröte", "Nouvelle Aube", "Nuevo Amanecer", "Nuova Alba", "Novo Amanhecer", "新たなる夜明け", "새로운 새벽"),
    "Bloodlines": ("Blutlinien", "Lignées", "Linajes", "Stirpi", "Linhagens", "ブラッドライン", "혈통"),
    "Revolution": ("Revolution", "Révolution", "Revolución", "Rivoluzione", "Revolução", "レボリューション", "레볼루션"),
    "The Last Stand": ("Das letzte Gefecht", "Le Dernier Combat", "La Última Batalla", "L'Ultima Difesa", "A Última Batalha", "最後の戦い", "최후의 결전"),
    "Ascension": ("Aufstieg", "L'Ascension", "Ascensión", "Ascesa", "Ascensão", "アセンション", "어센션"),
    "Origins": ("Ursprünge", "Les Origines", "Orígenes", "Origini", "Origens", "オリジンズ", "오리진"),
    "Vengeance": ("Vergeltung", "La Vengeance", "Venganza", "Vendetta", "Vingança", "復讐", "복수"),
    "Eternal Night": ("Ewige Nacht", "Nuit Éternelle", "Noche Eterna", "Notte Eterna", "Noite Eterna", "永遠の夜", "영원한 밤"),
    "Broken Seal": ("Das gebrochene Siegel", "Le Sceau Brisé", "El Sello Roto", "Il Sigillo Spezzato", "O Selo Quebrado", "破られた封印", "깨진 봉인"),
    "Rising Sun": ("Aufgehende Sonne", "Soleil Levant", "Sol Naciente", "Sol Levante", "Sol Nascente", "ライジングサン", "떠오르는 태양"),
    "Cold War": ("Kalter Krieg", "Guerre Froide", "Guerra Fría", "Guerra Fredda", "Guerra Fria", "コールドウォー", "냉전"),
    "The Reckoning": ("Die Abrechnung", "Le Jugement", "El Juicio", "La Resa dei Conti", "O Acerto de Contas", "審判の時", "심판의 날"),
    "Shattered Dreams": ("Zerbrochene Träume", "Rêves Brisés", "Sueños Rotos", "Sogni Infranti", "Sonhos Despedaçados", "砕かれた夢", "부서진 꿈"),
    "Wild Hunt": ("Die wilde Jagd", "La Chasse Sauvage", "La Cacería Salvaje", "La Caccia Selvaggia", "A Caçada Selvagem", "ワイルドハント", "와일드 헌트"),
    "Iron Throne": ("Der eiserne Thron", "Le Trône de Fer", "El Trono de Hierro", "Il Trono di Spade", "O Trono de Ferro", "鉄の玉座", "철의 왕좌"),
}  # fmt: skip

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

EMULATORS = [
    "retroarch",
    "mednafen",
    "mame",
    "snes9x",
    "mupen64plus",
    "pcsx2",
    "ppsspp",
    "dolphin",
    "mgba",
    "desmume",
    "duckstation",
    "flycast",
    "melonds",
]

DEVICE_CLIENTS = [
    ("Web", "web", "1.0.0"),
    ("muOS", "grout", "2.3.1"),
    ("Android", "argosy-launcher", "0.9.4"),
    ("Steam Deck", "emudeck", "2.1.0"),
    ("ROCKNIX", "knulli-sync", "1.4.2"),
]

SAVE_EXTENSIONS = ["srm", "sav", "state", "mcr", "ldci"]
STATE_EXTENSIONS = ["state", "ss0", "ss1", "auto"]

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
# (least, p50, p90, p99, max) list lengths, measured 2026-11-17 on one
# 9,172-game library.
LIST_SHAPES: dict[str, tuple[int, int, int, int, int]] = {
    "igdb.alternative_names": (0, 2, 6, 11, 16),
    "igdb.keywords": (0, 5, 26, 80, 213),
    "igdb.platforms": (0, 2, 5, 10, 17),
    "ss.alternative_names": (0, 3, 4, 8, 12),
}
_SS_MEDIA_KEYS = get_type_hints(SSMetadataMedia)
SS_MEDIA_KINDS = tuple(
    key.removesuffix("_url") for key in _SS_MEDIA_KEYS if key.endswith("_url")
)
SS_PATH_KINDS = tuple(
    kind for kind in SS_MEDIA_KINDS if f"{kind}_path" in _SS_MEDIA_KEYS
)


# ---------------------------------------------------------------------------
# Small helpers.
# ---------------------------------------------------------------------------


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


def rand_hex(rng: random.Random, nbytes: int) -> str:
    return "%0*x" % (nbytes * 2, rng.getrandbits(nbytes * 8))


def slugify(value: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "-" for c in value)
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")[:380]


class Ids:
    """Hands out monotonically increasing integer primary keys per table."""

    def __init__(self, start: dict[str, int]) -> None:
        self._next = dict(start)

    def take(self, table: str, count: int = 1) -> int:
        first = self._next[table]
        self._next[table] = first + count
        return first


# ---------------------------------------------------------------------------
# Platform pool.
# ---------------------------------------------------------------------------


def build_platform_pool() -> list[dict[str, Any]]:
    """Real platform definitions joined across IGDB/Moby/ScreenScraper."""
    pool: list[dict[str, Any]] = []
    for ups, igdb in IGDB_PLATFORM_LIST.items():
        moby = MOBYGAMES_PLATFORM_LIST.get(ups)
        ss = SCREENSAVER_PLATFORM_LIST.get(ups)
        slug = igdb["slug"]
        pool.append(
            {
                "ups": ups,
                "slug": slug,
                "name": igdb["name"],
                "category": igdb.get("category") or "",
                "generation": igdb.get("generation"),
                "family_name": igdb.get("family_name") or "",
                "family_slug": igdb.get("family_slug") or "",
                "url": igdb.get("url") or "",
                "url_logo": igdb.get("url_logo") or "",
                "igdb_id": igdb.get("id"),
                "moby_id": moby.get("id") if moby else None,
                "ss_id": ss.get("id") if ss else None,
                "extensions": EXTENSIONS_BY_SLUG.get(
                    slug,
                    (
                        ["chd", "iso", "cue"]
                        if any(h in slug for h in DISC_HINTS)
                        else ["zip", "bin", "rom"]
                    ),
                ),
            }
        )
    return pool


# ---------------------------------------------------------------------------
# Per-game "facts" and provider metadata builders.
# ---------------------------------------------------------------------------


def make_title(rng: random.Random) -> str:
    title = f"{rng.choice(TITLE_PREFIXES)} {rng.choice(TITLE_NOUNS)}"
    if rng.random() < 0.45:
        title += f": {rng.choice(TITLE_SUBTITLES)}"
    seq = rng.choice(SEQUEL_TAGS)
    if seq:
        title += f" {seq}"
    return title[:300]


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


def title_parts(title: str) -> tuple[str, str, str, str]:
    """The prefix, noun, subtitle and sequel tag `make_title` built `title` from."""
    main, _, subtitle = title.partition(": ")
    rest = subtitle if subtitle else main
    head, _, last = rest.rpartition(" ")
    sequel = last if head and last in SEQUEL_TAGS else ""
    if sequel:
        rest = head
    if subtitle:
        subtitle = rest
    else:
        main = rest
    prefix = next(p for p in TITLE_PREFIXES if main.startswith(f"{p} "))
    return prefix, main.removeprefix(f"{prefix} "), subtitle, sequel


def _to_hiragana(katakana: str) -> str:
    # Katakana U+30A1 to U+30F6 each sit 0x60 above the hiragana for the same sound.
    return "".join(
        chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30F6 else c for c in katakana
    )


def regional_titles(more: random.Random, f: dict[str, Any]) -> list[str]:
    """The names a game is released under around the world, most common first."""
    # Europe keeps the title's words and translates the subtitle; Japan and
    # Korea transliterate the whole title.
    prefix, noun, subtitle, sequel = title_parts(f["title"])
    seq = f" {sequel}" if sequel else ""
    main = f"{prefix} {noun}{seq}"
    translated = dict(
        zip(SUBTITLE_LANGUAGES, SUBTITLE_TRANSLATIONS.get(subtitle, ()), strict=False)
    )
    ja = TITLE_WORDS_JA_KO[prefix][0] + TITLE_WORDS_JA_KO[noun][0] + sequel
    ko = f"{TITLE_WORDS_JA_KO[prefix][1]} {TITLE_WORDS_JA_KO[noun][1]}{seq}"
    if subtitle:
        ja += f" 〜{translated['ja']}〜"
        ko += f": {translated['ko']}"
    europe = [
        (
            f"{main} : {translated[lang]}"
            if lang == "fr"
            else f"{main}: {translated[lang]}"
        )
        for lang in ("de", "fr", "es", "it", "pt")
        if subtitle
    ]
    more.shuffle(europe)
    first, *partners = f["companies"]
    initials = "".join(
        word[0] for word in f"{prefix} {noun}".split() if word[0].isupper()
    )
    names = [f"{initials} {sequel}" if len(sequel) > 3 else f"{initials}{sequel}"]
    if subtitle:
        names.append(main)
    names += europe
    names += [f"{first} {f['title']}", f"{first}'s {f['title']}"]
    names += [f"{first}•{partner} {f['title']}" for partner in partners]
    names += [ko, ja]
    # A franchise's publisher brands every regional release too.
    if f["franchises"]:
        brands = [first, *(f"{first}-{partner}" for partner in partners)]
        names += [f"{brand} {name}" for brand in brands for name in europe]
    # Children's releases in Japan are often spelled in hiragana.
    if more.random() < 0.3:
        names.append(_to_hiragana(ja))
    return names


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


# ---------------------------------------------------------------------------
# Generation.
# ---------------------------------------------------------------------------


def rand_past(rng: random.Random, now: datetime, max_days: int = 730) -> datetime:
    return now - timedelta(days=rng.randint(0, max_days), seconds=rng.randint(0, 86400))


def bulk_insert(
    conn: Connection,
    model: type[BaseModel],
    rows: list[dict[str, Any]],
    chunk: int = 1000,
) -> None:
    """Insert rows as multi-VALUES statements.

    Not `executemany`: MariaDB Connector/Python's bulk path silently drops all
    but the first row when a column mixes NULL and non-NULL across the batch,
    which most of these tables do (optional provider ids, hashes, covers).
    One statement per chunk keeps the speed without that failure mode.
    """
    if not rows:
        return
    for i in range(0, len(rows), chunk):
        conn.execute(insert(model).values(rows[i : i + chunk]))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--roms",
        type=int,
        default=100_000,
        help="Number of roms to generate (default: 100000)",
    )
    parser.add_argument(
        "--platforms",
        type=int,
        default=40,
        help="Number of platforms to seed (default: 40)",
    )
    parser.add_argument(
        "--users", type=int, default=12, help="Number of users to seed (default: 12)"
    )
    parser.add_argument(
        "--collections",
        type=int,
        default=40,
        help="Number of user collections (default: 40)",
    )
    parser.add_argument(
        "--soundtrack-share",
        type=float,
        default=0.08,
        help="Fraction of roms that get a soundtrack (default: 0.08)",
    )
    parser.add_argument(
        "--tracks-per-soundtrack",
        type=int,
        default=12,
        help="Upper bound on tracks per soundtracked rom (default: 12)",
    )
    parser.add_argument(
        "--play-sessions",
        type=int,
        default=20_000,
        help="Number of play sessions (default: 20000)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=2000,
        help="Roms generated and inserted per transaction",
    )
    parser.add_argument(
        "--seed", type=int, default=1337, help="RNG seed for reproducible output"
    )
    parser.add_argument(
        "--password", default="password", help="Plain password for every seeded user"
    )
    parser.add_argument(
        "--wipe",
        action="store_true",
        help="Delete existing rows from target tables first",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build rows in memory but do not write to the DB",
    )
    parser.add_argument(
        "--images",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Write cover, screenshot and media files on disk (default: on)",
    )
    parser.add_argument(
        "--resources-path",
        default=RESOURCES_BASE_PATH,
        help="Base dir for generated images (default: config RESOURCES_BASE_PATH)",
    )
    parser.add_argument(
        "--image-fidelity",
        type=int,
        choices=(1, 2, 3),
        default=1,
        help=(
            "How closely images match a real library: 1 mosaic (one size), "
            "2 shapes (real cover size mix, debug art), 3 weight (real bytes per "
            "pixel, some JPEG in big.png). Default: 1"
        ),
    )
    parser.add_argument(
        "--image-limit",
        type=int,
        default=None,
        help="Write image files for only the first N roms (default: all)",
    )
    parser.add_argument(
        "--image-weighted-every",
        type=int,
        default=10,
        help=(
            "At --image-fidelity 2, draw roms whose id is a multiple of N at level 3"
            " (real bytes, JPEG in big.png), for image-conversion work; 0 = none."
            " Default: 10"
        ),
    )
    parser.add_argument(
        "--image-media",
        action=argparse.BooleanOptionalAction,
        default=False,
        help=(
            "Also write ScreenScraper media (box3d, fanart...) for roms with SS data"
        ),
    )
    parser.add_argument(
        "--image-workers",
        type=int,
        default=os.cpu_count() or 1,
        help="Processes drawing images (default: all cores; 1 = inline)",
    )
    return parser.parse_args()


def _pin_utc(
    postgresql: bool,
) -> Callable[[DBAPIConnection, ConnectionPoolEntry], None]:
    """A connect listener pinning sessions to UTC, so timestamps never hit a DST gap."""

    def listener(dbapi_conn: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        if is_sqlite(sync_engine):
            return
        cur = dbapi_conn.cursor()
        try:
            cur.execute(
                "SET TIME ZONE 'UTC'" if postgresql else "SET time_zone = '+00:00'"
            )
        finally:
            cur.close()
        # PostgreSQL's SET is transactional: the pool's rollback on return would undo it.
        dbapi_conn.commit()

    return listener


@contextmanager
def _image_pool(args: argparse.Namespace) -> Iterator[ProcessPoolExecutor | None]:
    if not args.images or args.dry_run or args.image_workers <= 1:
        yield None
        return
    pool = ProcessPoolExecutor(args.image_workers)
    try:
        yield pool
    except BaseException:
        pool.shutdown(cancel_futures=True)
        raise
    pool.shutdown()


CHILD_AGE_LIMIT: Final = 10
PERSONAS: Final = {
    "parent": "admin, sees every ROM",
    "child": f"age limit {CHILD_AGE_LIMIT}, unrated ROMs hidden",
}


def _persona_rows(ids: Ids, pw_hash: str, now: datetime) -> list[dict[str, Any]]:
    """A parent admin and a child limited by age, to check visibility by hand."""
    rows = []
    for persona, role, age_limit, hide_unrated in (
        ("parent", Role.ADMIN, None, None),
        ("child", Role.USER, CHILD_AGE_LIMIT, True),
    ):
        uid = ids.take("users")
        username = f"{persona}_{uid}"
        rows.append(
            {
                "id": uid,
                "username": username,
                "hashed_password": pw_hash,
                "email": f"{username}@example.com",
                "enabled": True,
                "role": role,
                "avatar_path": "",
                "last_login": now,
                "last_active": now,
                "ra_username": "",
                "ra_progression": {},
                "ui_settings": {"theme": "dark", "uiVersion": "v2"},
                "age_limit": age_limit,
                "hide_unrated_roms": hide_unrated,
                "created_at": now,
                "updated_at": now,
            }
        )
    return rows


def main() -> int:
    args = _parse_args()
    pin_utc = _pin_utc(is_postgresql(sync_engine))
    event.listen(sync_engine, "connect", pin_utc)
    try:
        with _image_pool(args) as image_pool:
            return _seed(args, image_pool)
    finally:
        event.remove(sync_engine, "connect", pin_utc)
        # Pooled connections keep the pinned time zone, so close them with the listener.
        sync_engine.dispose()


def _seed(args: argparse.Namespace, image_pool: ProcessPoolExecutor | None) -> int:
    rng = random.Random(args.seed)  # nosec B311 - fake data, not security-sensitive
    now = datetime.now(timezone.utc)
    pool = build_platform_pool()
    if args.platforms > len(pool):
        args.platforms = len(pool)
    platforms = rng.sample(pool, k=args.platforms)
    # Zipf-ish weights so a few platforms dominate the library, like prod.
    weights = sorted((rng.random() ** 2 for _ in platforms), reverse=True)

    print(
        f"Seeding {args.roms:,} roms across {len(platforms)} platforms and {args.users} users (seed={args.seed})."
    )
    if args.dry_run:
        print("DRY RUN: nothing will be written.")

    from sqlalchemy import func, select

    from handler.auth.base_handler import auth_handler

    postgresql = is_postgresql(sync_engine)
    pw_hash = auth_handler.get_password_hash(args.password)

    # ----- decide starting primary keys (offset past any existing rows) -----
    id_tables = {
        "platforms": Platform,
        "users": User,
        "firmware": Firmware,
        "roms": Rom,
        "rom_files": RomFile,
        "saves": Save,
        "states": State,
        "screenshots": Screenshot,
        "rom_notes": RomNote,
        "rom_user": RomUser,
        "collections": Collection,
        "smart_collections": SmartCollection,
        "sync_sessions": SyncSession,
        "play_sessions": PlaySession,
        "client_tokens": ClientToken,
    }
    starts = {name: 1 for name in id_tables}
    if not args.dry_run:
        with sync_engine.connect() as conn:
            if args.wipe:
                _wipe(conn, postgresql)
                conn.commit()
            for name, model in id_tables.items():
                current = conn.execute(select(func.max(model.__table__.c.id))).scalar()
                starts[name] = (current or 0) + 1
    ids = Ids(starts)

    counts: dict[str, int] = {k: 0 for k in id_tables}
    counts.update(
        {"devices": 0, "collections_roms": 0, "device_save_sync": 0, "track_meta": 0}
    )
    # Tracks the last standalone rom per platform so a fraction of later roms
    # can reuse its igdb_id, surfacing them as regional siblings via the view.
    sibling_seed: dict[int, dict[str, Any]] = {}
    # Guards the unique (platform_id, fs_name) index across every batch.
    fs_names_by_platform: dict[int, set[str]] = {}

    # ----------------------------- platforms -------------------------------
    platform_rows = []
    for p in platforms:
        pid = ids.take("platforms")
        p["id"] = pid
        platform_rows.append(
            {
                "id": pid,
                "name": p["name"],
                "slug": p["slug"],
                "fs_slug": p["slug"],
                "igdb_id": p["igdb_id"],
                "moby_id": p["moby_id"],
                "ss_id": p["ss_id"],
                "igdb_slug": p["slug"],
                "category": p["category"],
                "generation": p["generation"],
                "family_name": p["family_name"],
                "family_slug": p["family_slug"],
                "url": p["url"],
                "url_logo": p["url_logo"],
                "aspect_ratio": "2 / 3",
                "missing_from_fs": False,
                "created_at": now,
                "updated_at": now,
            }
        )

    # ------------------------------- users ---------------------------------
    user_rows = []
    user_ids: list[int] = []
    for i in range(args.users):
        uid = ids.take("users")
        user_ids.append(uid)
        # Suffix with the assigned id so usernames/emails never collide with
        # rows already in the target database.
        if i == 0:
            username, role = f"admin_{uid}", Role.ADMIN
        else:
            username, role = f"user_{uid}", Role.USER
        created = rand_past(rng, now)
        user_rows.append(
            {
                "id": uid,
                "username": username,
                "hashed_password": pw_hash,
                "email": f"{username}@example.com",
                "enabled": True,
                "role": role,
                "avatar_path": "",
                "last_login": rand_past(rng, now, 30),
                "last_active": rand_past(rng, now, 7),
                "ra_username": "",
                "ra_progression": {},
                "ui_settings": {
                    "theme": rng.choice(["dark", "light"]),
                    "uiVersion": rng.choice(["v1", "v2"]),
                },
                "age_limit": None,
                "hide_unrated_roms": None,
                "created_at": created,
                "updated_at": created,
            }
        )
    # Outside user_ids and the rng, so a persona changes no other seeded row.
    persona_rows = _persona_rows(ids, pw_hash, now) if args.users else []
    user_rows.extend(persona_rows)

    # ------------------------------ devices --------------------------------
    device_rows = []
    user_devices: dict[int, list[str]] = {uid: [] for uid in user_ids}
    token_rows = []
    for uid in user_ids:
        for _ in range(rng.randint(1, 3)):
            did = rand_hex(rng, 16)
            user_devices[uid].append(did)
            plat, client, ver = rng.choice(DEVICE_CLIENTS)
            seen = rand_past(rng, now, 30)
            device_rows.append(
                {
                    "id": did,
                    "user_id": uid,
                    "name": f"{plat} device",
                    "platform": plat,
                    "client": client,
                    "client_version": ver,
                    "ip_address": f"192.168.{rng.randint(0, 255)}.{rng.randint(2, 254)}",
                    "mac_address": ":".join(rand_hex(rng, 1) for _ in range(6)),
                    "hostname": f"host-{rand_hex(rng, 3)}",
                    "client_device_identifier": rand_hex(rng, 8),
                    "sync_mode": rng.choice(list(SyncMode)),
                    "sync_enabled": True,
                    "sync_config": None,
                    "last_seen": seen,
                    "created_at": rand_past(rng, now),
                    "updated_at": seen,
                }
            )
        tid = ids.take("client_tokens")
        token_rows.append(
            {
                "id": tid,
                "user_id": uid,
                "name": "default token",
                "hashed_token": rand_hex(rng, 32),
                "scopes": "me.read roms.read assets.read assets.write",
                "enabled": True,
                "expires_at": None,
                "last_used_at": rand_past(rng, now, 5),
                "device_id": user_devices[uid][0] if user_devices[uid] else None,
                "created_at": rand_past(rng, now),
                "updated_at": now,
            }
        )

    # ------------------------------ firmware -------------------------------
    firmware_rows = []
    for p in platforms:
        for _ in range(rng.randint(0, 4)):
            fid = ids.take("firmware")
            fname = f"{p['slug']}_bios_{rand_hex(rng, 2)}.bin"
            parts = compute_file_name_parts(fname)
            firmware_rows.append(
                {
                    "id": fid,
                    "platform_id": p["id"],
                    "file_name": fname,
                    "file_name_no_tags": parts.no_tags,
                    "file_name_no_ext": parts.no_ext,
                    "file_extension": parts.extension,
                    "file_path": f"{p['slug']}/bios",
                    "file_size_bytes": rng.randint(1024, 4 * 1024 * 1024),
                    "crc_hash": rand_hex(rng, 4),
                    "md5_hash": rand_hex(rng, 16),
                    "sha1_hash": rand_hex(rng, 20),
                    "is_verified": rng.random() < 0.7,
                    "missing_from_fs": False,
                    "created_at": now,
                    "updated_at": now,
                }
            )

    if not args.dry_run:
        with sync_engine.begin() as conn:
            bulk_insert(conn, Platform, platform_rows)
            bulk_insert(conn, User, user_rows)
            bulk_insert(conn, Device, device_rows)
            bulk_insert(conn, ClientToken, token_rows)
            bulk_insert(conn, Firmware, firmware_rows)
            if postgresql:
                _advance_sequences(conn, (Platform, User, ClientToken, Firmware))
    counts["platforms"] = len(platform_rows)
    counts["users"] = len(user_rows)
    counts["devices"] = len(device_rows)
    counts["client_tokens"] = len(token_rows)
    counts["firmware"] = len(firmware_rows)

    # -------------------------------- roms ---------------------------------
    rom_id_base = starts["roms"]
    images_written = 0
    if args.images and not args.dry_run:
        print(f"Writing image files under {args.resources_path}")
    t0 = time.time()
    # Images are planned inline (their paths go into the rows) and drawn per batch.
    drawing: Iterator[None] = iter(())
    for batch_start in range(0, args.roms, args.batch_size):
        batch_end = min(batch_start + args.batch_size, args.roms)
        image_jobs: list[RomImageJob] = []
        rom_rows, file_rows, ru_rows = [], [], []
        track_rows: list[dict[str, Any]] = []
        save_rows, state_rows, shot_rows, note_rows = [], [], [], []
        dss_rows: list[dict[str, Any]] = []

        for _ in range(batch_start, batch_end):
            platform = rng.choices(platforms, weights=weights, k=1)[0]
            rid = ids.take("roms")

            # Some roms are a different region/revision of a prior game on the
            # same platform: reuse its facts + igdb_id so the sibling view links
            # them, exactly like a real multi-region library.
            seed = sibling_seed.get(platform["id"])
            is_sibling = seed is not None and rng.random() < 0.07
            if seed and is_sibling:
                f = dict(seed["facts"])
                f["region"] = rng.choice(REGIONS)
                f["revision"] = (
                    f"Rev {rng.randint(1, 3)}" if rng.random() < 0.3 else None
                )
            else:
                f = make_facts(rng, platform)
            ext = rng.choice(platform["extensions"])

            # Named the way No-Intro and Redump name dumps.
            tags = f" ({f['region']})"
            if f["region"] == "Europe" and len(f["languages"]) > 1:
                tags += f" ({','.join(lang.title() for lang in f['languages'])})"
            if f["revision"]:
                tags += f" ({f['revision']})"
            dump_title = f["title"].replace(": ", " - ")
            fs_name = f"{dump_title}{tags}.{ext}"[:445]
            # `roms` is uniquely indexed on (platform_id, fs_name) and the title
            # pools are small enough to collide, so disambiguate repeats.
            used_names = fs_names_by_platform.setdefault(platform["id"], set())
            if fs_name in used_names:
                dedupe = 2
                while f"{dump_title}{tags} (v{dedupe}).{ext}"[:445] in used_names:
                    dedupe += 1
                fs_name = f"{dump_title}{tags} (v{dedupe}).{ext}"[:445]
            used_names.add(fs_name)
            parts = compute_file_name_parts(fs_name)
            multi_disc = rng.random() < 0.08
            size = rng.randint(256 * 1024, 8 * 1024 * 1024 * 1024)
            created = rand_past(rng, now)
            hashable = ext not in ("iso", "cso", "wbfs")

            # Provider presence is sparse and overlapping, like a real scan.
            has_igdb = is_sibling or rng.random() < 0.72
            has_moby = rng.random() < 0.45
            has_ss = rng.random() < 0.55
            has_ra = hashable and rng.random() < 0.30
            has_lb = rng.random() < 0.40
            has_hash = rng.random() < 0.35
            has_hltb = rng.random() < 0.30
            has_fp = platform["slug"] in ("flash", "browser") or rng.random() < 0.05
            igdb_id = (
                seed["igdb_id"]
                if seed and is_sibling
                else (rng.randint(1, 300000) if has_igdb else None)
            )
            if not is_sibling and igdb_id is not None:
                sibling_seed[platform["id"]] = {"igdb_id": igdb_id, "facts": f}

            # n_shots is drawn even without images, so the image flags never shift the rows.
            n_shots = rng.randint(0, 4)
            media_paths: dict[str, str] = {}
            with_images = args.images and (
                args.image_limit is None or rid - rom_id_base < args.image_limit
            )
            if with_images:
                job = RomImageJob(
                    resources_base=args.resources_path,
                    seed=args.seed,
                    platform_id=platform["id"],
                    rom_id=rid,
                    fidelity=rom_fidelity(
                        args.image_fidelity, rid, args.image_weighted_every
                    ),
                    n_screenshots=n_shots,
                    with_media=args.image_media and has_ss,
                    caption=RomCaption(f["title"], platform["name"], f["region"]),
                )
                seeded = plan_rom_images(job)
                if seeded.large and not args.dry_run:
                    image_jobs.append(job)
                path_cover_s, path_cover_l = seeded.small, seeded.large
                path_screenshots, media_paths = seeded.screenshots, seeded.media_paths
                images_written += seeded.files_written
            else:
                path_cover_s = path_cover_l = ""
                path_screenshots = []

            rom_folder = f"{platform['slug']}/roms"
            rom_rows.append(
                {
                    "id": rid,
                    "platform_id": platform["id"],
                    "igdb_id": igdb_id,
                    "moby_id": rng.randint(1, 200000) if has_moby else None,
                    "ss_id": rng.randint(1, 200000) if has_ss else None,
                    "ra_id": rng.randint(1, 30000) if has_ra else None,
                    "launchbox_id": rng.randint(1, 100000) if has_lb else None,
                    "hasheous_id": rng.randint(1, 100000) if has_hash else None,
                    "hltb_id": rng.randint(1, 100000) if has_hltb else None,
                    "sgdb_id": None,
                    "tgdb_id": None,
                    "flashpoint_id": rand_hex(rng, 8) if has_fp else None,
                    "gamelist_id": None,
                    "libretro_id": None,
                    "fs_name": fs_name,
                    "fs_name_no_tags": parts.no_tags,
                    "fs_name_no_ext": parts.no_ext,
                    "fs_extension": parts.extension,
                    "fs_path": rom_folder,
                    "full_path_hash": compute_full_path_hash(rom_folder, fs_name),
                    "fs_size_bytes": size,
                    "name": f["title"],
                    "name_sort_key": compute_name_sort_key(f["title"]),
                    "slug": f["slug"],
                    "summary": f["summary"],
                    "igdb_metadata": build_igdb_metadata(rng, f) if has_igdb else {},
                    "moby_metadata": (
                        build_moby_metadata(rng, f, platform) if has_moby else {}
                    ),
                    "ss_metadata": (
                        build_ss_metadata(rng, f) | media_paths if has_ss else {}
                    ),
                    "ra_metadata": build_ra_metadata(rng, f) if has_ra else {},
                    "launchbox_metadata": (
                        build_launchbox_metadata(rng, f) if has_lb else {}
                    ),
                    "hasheous_metadata": (
                        build_hasheous_metadata(rng) if has_hash else {}
                    ),
                    "hltb_metadata": build_hltb_metadata(rng, f) if has_hltb else {},
                    "flashpoint_metadata": (
                        build_flashpoint_metadata(rng, f) if has_fp else {}
                    ),
                    "gamelist_metadata": {},
                    "manual_metadata": {},
                    "path_cover_s": path_cover_s,
                    "path_cover_l": path_cover_l,
                    "url_cover": "",
                    "path_manual": "",
                    "url_manual": "",
                    "path_screenshots": path_screenshots,
                    "url_screenshots": [],
                    "revision": f["revision"],
                    "version": None,
                    "regions": [f["region"]],
                    "languages": f["languages"],
                    "tags": [],
                    "crc_hash": rand_hex(rng, 4) if hashable else None,
                    "md5_hash": rand_hex(rng, 16) if hashable else None,
                    "sha1_hash": rand_hex(rng, 20) if hashable else None,
                    "ra_hash": rand_hex(rng, 16) if has_ra else None,
                    "missing_from_fs": rng.random() < 0.02,
                    "created_at": created,
                    "updated_at": created,
                }
            )
            # A Core insert skips the mapper events that fill these on the model.
            rom_rows[-1].update(compute_derived_columns(rom_rows[-1]))

            # Rom files: one per disc, plus the occasional manual.
            n_files = rng.randint(2, 4) if multi_disc else 1
            for disc in range(n_files):
                fid = ids.take("rom_files")
                if n_files > 1:
                    file_name = f"{f['title']} (Disc {disc + 1}).{ext}"
                    fsize = size // n_files
                else:
                    file_name, fsize = fs_name, size
                file_rows.append(
                    {
                        "id": fid,
                        "rom_id": rid,
                        "file_name": file_name,
                        "file_path": (
                            f"{platform['slug']}/roms/{f['slug']}"
                            if multi_disc
                            else f"{platform['slug']}/roms"
                        ),
                        "file_size_bytes": fsize,
                        "last_modified": created.timestamp(),
                        "crc_hash": rand_hex(rng, 4) if hashable else None,
                        "md5_hash": rand_hex(rng, 16) if hashable else None,
                        "sha1_hash": rand_hex(rng, 20) if hashable else None,
                        "ra_hash": rand_hex(rng, 16) if has_ra else None,
                        "chd_sha1_hash": rand_hex(rng, 20) if ext == "chd" else None,
                        "archive_members": None,
                        "category": RomFileCategory.GAME,
                        "missing_from_fs": False,
                        "created_at": created,
                        "updated_at": created,
                    }
                )
            # Soundtrack: a share of roms ship tagged audio next to the game,
            # which is what the /api/music endpoints and the Jukebox read.
            if rng.random() < args.soundtrack_share:
                album = f"{f['title']} Original Soundtrack"
                composer = rng.choice(COMPOSERS)
                track_genre = rng.choice(TRACK_GENRES)
                year = f.get("year")
                n_tracks = rng.randint(3, max(3, args.tracks_per_soundtrack))
                for number, title in enumerate(
                    rng.sample(TRACK_TITLES, k=min(n_tracks, len(TRACK_TITLES))),
                    start=1,
                ):
                    fid = ids.take("rom_files")
                    file_rows.append(
                        {
                            "id": fid,
                            "rom_id": rid,
                            "file_name": f"{number:02d} - {title}.mp3",
                            "file_path": f"{platform['slug']}/roms/{f['slug']}/soundtrack",
                            "file_size_bytes": rng.randint(1_500_000, 9_000_000),
                            "last_modified": created.timestamp(),
                            "crc_hash": None,
                            "md5_hash": None,
                            "sha1_hash": None,
                            "ra_hash": None,
                            "chd_sha1_hash": None,
                            "archive_members": None,
                            "category": RomFileCategory.SOUNDTRACK,
                            "missing_from_fs": False,
                            "created_at": created,
                            "updated_at": created,
                        }
                    )
                    track_rows.append(
                        {
                            "rom_file_id": fid,
                            "rom_id": rid,
                            "title": title,
                            "artist": composer,
                            "album": album,
                            "genre": track_genre,
                            "year": year,
                            "track": number,
                            "disc": 1,
                            "duration_seconds": float(rng.randint(45, 320)),
                            "has_embedded_cover": rng.random() < 0.3,
                            "cover_path": None,
                            "created_at": created,
                            "updated_at": created,
                        }
                    )

            if rng.random() < 0.15:
                fid = ids.take("rom_files")
                man_name = f"{f['title']} (Manual).pdf"
                file_rows.append(
                    {
                        "id": fid,
                        "rom_id": rid,
                        "file_name": man_name,
                        "file_path": f"{platform['slug']}/roms/{f['slug']}",
                        "file_size_bytes": rng.randint(50_000, 5_000_000),
                        "last_modified": created.timestamp(),
                        "crc_hash": None,
                        "md5_hash": None,
                        "sha1_hash": None,
                        "ra_hash": None,
                        "chd_sha1_hash": None,
                        "archive_members": None,
                        "category": RomFileCategory.MANUAL,
                        "missing_from_fs": False,
                        "created_at": created,
                        "updated_at": created,
                    }
                )

            # Per-user playthrough state for a random subset.
            interacted = rng.sample(
                user_ids,
                k=min(
                    len(user_ids),
                    rng.choices([0, 1, 2, 3], weights=[40, 35, 15, 10])[0],
                ),
            )
            for idx, uid in enumerate(interacted):
                ruid = ids.take("rom_user")
                played = rand_past(rng, now, 120) if rng.random() < 0.7 else None
                ru_rows.append(
                    {
                        "id": ruid,
                        "rom_id": rid,
                        "user_id": uid,
                        "is_main_sibling": idx == 0,
                        "last_played": played,
                        "backlogged": rng.random() < 0.2,
                        "now_playing": rng.random() < 0.05,
                        "hidden": rng.random() < 0.03,
                        "rating": rng.randint(0, 10),
                        "difficulty": rng.randint(0, 10),
                        "completion": rng.randint(0, 100),
                        "status": (
                            rng.choice(list(RomUserStatus))
                            if rng.random() < 0.6
                            else None
                        ),
                        "created_at": created,
                        "updated_at": played or created,
                    }
                )

                # Saves / states / screenshots belong to a user who played.
                if rng.random() < 0.35:
                    for _ in range(rng.randint(1, 3)):
                        sid = ids.take("saves")
                        emu = rng.choice(EMULATORS)
                        sname = f"{f['title']}.{rng.choice(SAVE_EXTENSIONS)}"
                        sparts = compute_file_name_parts(sname)
                        dev = (
                            rng.choice(user_devices[uid]) if user_devices[uid] else None
                        )
                        save_rows.append(
                            {
                                "id": sid,
                                "rom_id": rid,
                                "user_id": uid,
                                "file_name": sname,
                                "file_name_no_tags": sparts.no_tags,
                                "file_name_no_ext": sparts.no_ext,
                                "file_extension": sparts.extension,
                                "file_path": f"users/{uid}/saves/{platform['slug']}/{rid}/{emu}",
                                "file_size_bytes": rng.randint(1024, 8 * 1024 * 1024),
                                "emulator": emu,
                                "slot": rng.choice(["1", "2", "3", "auto", None]),
                                "content_hash": rand_hex(rng, 16),
                                "origin_device_id": dev,
                                "is_public": rng.random() < 0.1,
                                "missing_from_fs": False,
                                "created_at": created,
                                "updated_at": created,
                            }
                        )
                        if dev and rng.random() < 0.6:
                            dss_rows.append(
                                {
                                    "device_id": dev,
                                    "save_id": sid,
                                    "last_synced_at": rand_past(rng, now, 10),
                                    "is_untracked": False,
                                    "created_at": created,
                                    "updated_at": now,
                                }
                            )
                if rng.random() < 0.30:
                    for _ in range(rng.randint(1, 4)):
                        stid = ids.take("states")
                        emu = rng.choice(EMULATORS)
                        stname = f"{f['title']}.{rng.choice(STATE_EXTENSIONS)}"
                        stparts = compute_file_name_parts(stname)
                        state_rows.append(
                            {
                                "id": stid,
                                "rom_id": rid,
                                "user_id": uid,
                                "file_name": stname,
                                "file_name_no_tags": stparts.no_tags,
                                "file_name_no_ext": stparts.no_ext,
                                "file_extension": stparts.extension,
                                "file_path": f"users/{uid}/states/{platform['slug']}/{rid}/{emu}",
                                "file_size_bytes": rng.randint(
                                    64 * 1024, 32 * 1024 * 1024
                                ),
                                "emulator": emu,
                                "is_public": rng.random() < 0.1,
                                "missing_from_fs": False,
                                "created_at": created,
                                "updated_at": created,
                            }
                        )
                if rng.random() < 0.40:
                    for _ in range(rng.randint(1, 5)):
                        scid = ids.take("screenshots")
                        scname = f"{f['title']}-{rand_hex(rng, 3)}.png"
                        scparts = compute_file_name_parts(scname)
                        shot_rows.append(
                            {
                                "id": scid,
                                "rom_id": rid,
                                "user_id": uid,
                                "file_name": scname,
                                "file_name_no_tags": scparts.no_tags,
                                "file_name_no_ext": scparts.no_ext,
                                "file_extension": scparts.extension,
                                "file_path": f"users/{uid}/screenshots/{platform['slug']}/{rid}",
                                "file_size_bytes": rng.randint(
                                    20 * 1024, 4 * 1024 * 1024
                                ),
                                "is_gallery": rng.random() < 0.5,
                                "is_public": rng.random() < 0.2,
                                "missing_from_fs": False,
                                "created_at": created,
                                "updated_at": created,
                            }
                        )
                if rng.random() < 0.05:
                    nid = ids.take("rom_notes")
                    note_rows.append(
                        {
                            "id": nid,
                            "rom_id": rid,
                            "user_id": uid,
                            "title": f"Notes #{idx}",
                            "content": "Remember the boss pattern on stage 3.",
                            "is_public": rng.random() < 0.3,
                            "tags": rng.sample(
                                ["tip", "bug", "secret", "todo"], k=rng.randint(0, 2)
                            ),
                            "created_at": created,
                            "updated_at": created,
                        }
                    )

        # A pool draws this batch while the next one is built; list() waits for the
        # previous batch and re-raises any worker's error.
        previous, drawing = drawing, (
            image_pool.map(draw_rom_images, image_jobs, chunksize=4)
            if image_pool is not None
            else map(draw_rom_images, image_jobs)
        )
        list(previous)

        if not args.dry_run:
            with sync_engine.begin() as conn:
                # Each rom row carries several KB of metadata JSON, and a
                # 1000-row statement can drop the connection.
                bulk_insert(conn, Rom, rom_rows, chunk=100)
                bulk_insert(conn, RomFile, file_rows)
                bulk_insert(conn, TrackMeta, track_rows)
                bulk_insert(conn, RomUser, ru_rows)
                bulk_insert(conn, Save, save_rows)
                bulk_insert(conn, State, state_rows)
                bulk_insert(conn, Screenshot, shot_rows)
                bulk_insert(conn, RomNote, note_rows)
                bulk_insert(conn, DeviceSaveSync, dss_rows)
                if postgresql:
                    _advance_sequences(
                        conn, (Rom, RomFile, RomUser, Save, State, Screenshot, RomNote)
                    )

        counts["roms"] += len(rom_rows)
        counts["rom_files"] += len(file_rows)
        counts["track_meta"] += len(track_rows)
        counts["rom_user"] += len(ru_rows)
        counts["saves"] += len(save_rows)
        counts["states"] += len(state_rows)
        counts["screenshots"] += len(shot_rows)
        counts["rom_notes"] += len(note_rows)
        counts["device_save_sync"] += len(dss_rows)

        done = batch_end
        rate = done / max(time.time() - t0, 1e-6)
        print(f"  roms {done:,}/{args.roms:,}  ({rate:,.0f}/s)", flush=True)

    rom_id_last = ids.take("roms") - 1  # next free id - 1 == last assigned
    all_rom_ids = range(rom_id_base, rom_id_last + 1)

    # ----------------------------- collections -----------------------------
    coll_rows, coll_rom_rows, smart_rows = [], [], []
    for c in range(args.collections):
        cid = ids.take("collections")
        owner = rng.choice(user_ids)
        sample_n = rng.randint(10, min(500, len(all_rom_ids)))
        members = rng.sample(list(all_rom_ids), k=sample_n)
        created = rand_past(rng, now)
        coll_rows.append(
            {
                "id": cid,
                "name": f"{rng.choice(['Favorites', 'Backlog', 'Co-op Night', 'Speedruns', 'RPG Marathon', 'Childhood'])} {c}",
                "description": "An auto-generated test collection.",
                "is_public": rng.random() < 0.4,
                "is_favorite": c == 0,
                "path_cover_l": "",
                "path_cover_s": "",
                "url_cover": "",
                "user_id": owner,
                "created_at": created,
                "updated_at": created,
            }
        )
        for rid in members:
            coll_rom_rows.append(
                {
                    "collection_id": cid,
                    "rom_id": rid,
                    "created_at": created,
                    "updated_at": created,
                }
            )

    for _s in range(max(1, args.collections // 8)):
        sid = ids.take("smart_collections")
        sample_n = rng.randint(5, min(200, len(all_rom_ids)))
        members = rng.sample(list(all_rom_ids), k=sample_n)
        genre = rng.choice(GENRES)
        smart_rows.append(
            {
                "id": sid,
                "name": f"All {genre}",
                "description": f"Every {genre} game.",
                "is_public": rng.random() < 0.5,
                "rom_ids": members,
                "path_covers_small": [],
                "path_covers_large": [],
                "filter_criteria": {"genres": [genre]},
                "user_id": rng.choice(user_ids),
                "created_at": now,
                "updated_at": now,
            }
        )

    # --------------------------- sync sessions -----------------------------
    sync_rows = []
    all_device_ids = [(uid, d) for uid, ds in user_devices.items() for d in ds]
    for _ in range(min(len(all_device_ids) * 2, 2000)):
        uid, dev = rng.choice(all_device_ids)
        ssid = ids.take("sync_sessions")
        started = rand_past(rng, now, 30)
        planned = rng.randint(0, 50)
        completed = rng.randint(0, planned)
        sync_rows.append(
            {
                "id": ssid,
                "device_id": dev,
                "user_id": uid,
                "status": rng.choice(list(SyncSessionStatus)),
                "initiated_at": started,
                "completed_at": started + timedelta(seconds=rng.randint(1, 600)),
                "operations_planned": planned,
                "operations_completed": completed,
                "operations_failed": planned - completed,
                "error_message": None,
                "created_at": started,
                "updated_at": now,
            }
        )

    # ---------------------------- play sessions ----------------------------
    play_rows = []
    rom_id_list = list(all_rom_ids)
    for _ in range(args.play_sessions):
        uid = rng.choice(user_ids)
        dev = rng.choice(user_devices[uid]) if user_devices[uid] else None
        psid = ids.take("play_sessions")
        start = rand_past(rng, now, 180)
        dur = rng.randint(60_000, 4 * 3600_000)
        play_rows.append(
            {
                "id": psid,
                "user_id": uid,
                "device_id": dev,
                "rom_id": rng.choice(rom_id_list),
                "save_slot": rng.choice(["1", "2", "auto", None]),
                "start_time": start,
                "end_time": start + timedelta(milliseconds=dur),
                "duration_ms": dur,
                "created_at": start,
                "updated_at": start,
            }
        )

    if not args.dry_run:
        with sync_engine.begin() as conn:
            bulk_insert(conn, Collection, coll_rows)
            bulk_insert(conn, CollectionRom, coll_rom_rows)
            bulk_insert(conn, SmartCollection, smart_rows)
            bulk_insert(conn, SyncSession, sync_rows)
            bulk_insert(conn, PlaySession, play_rows)
            if postgresql:
                _advance_sequences(
                    conn, (Collection, SmartCollection, SyncSession, PlaySession)
                )
    counts["collections"] = len(coll_rows)
    counts["collections_roms"] = len(coll_rom_rows)
    counts["smart_collections"] = len(smart_rows)
    counts["sync_sessions"] = len(sync_rows)
    counts["play_sessions"] = len(play_rows)

    list(drawing)

    # The handlers group siblings on each ROM write, which the bulk insert skips.
    if not args.dry_run:
        db_rom_handler.rebuild_sibling_groups()
        _analyze(postgresql)

    # Rows written straight to the database don't rotate the gallery and feed
    # caches in Redis, so rotate them here.
    if not args.dry_run:
        try:
            db_rom_handler.invalidate_filter_values_cache()
            invalidate_all_cached_feeds()
        except RedisError as exc:
            print(
                f"Warning: could not rotate the gallery cache ({exc}); "
                "the seed is saved, but the gallery may show old lists until it is.",
                file=sys.stderr,
            )

    # ------------------------------- report --------------------------------
    elapsed = time.time() - t0
    print("\nDone in %.1fs. Row counts:" % elapsed)
    for name in sorted(counts):
        print(f"  {name:<20} {counts[name]:>12,}")
    if args.images:
        label = "image files (planned)" if args.dry_run else "image files"
        print(f"  {label:<20} {images_written:>12,}")
    if not args.dry_run and user_rows:
        print(
            f"\nLogin with username '{user_rows[0]['username']}' "
            "and the password passed via --password (default: 'password')."
        )
        for row in persona_rows:
            print(f"  {row['username']}: {PERSONAS[row['username'].split('_')[0]]}")
    return 0


def _advance_sequences(conn: Connection, models: Iterable[type[BaseModel]]) -> None:
    """Move each PostgreSQL id sequence past the explicit ids inserted here."""
    # Unlike AUTO_INCREMENT, a sequence ignores explicit ids. The sequence's own
    # last value keeps this from moving it back past ids the app already drew.
    from sqlalchemy import text

    for model in models:
        t = model.__tablename__
        # nosec B608 - table names come from the script's own models, not user input
        conn.execute(
            text(
                "SELECT setval(s.seq, GREATEST("  # nosec B608
                f"(SELECT COALESCE(MAX(id), 0) FROM {t}),"
                " COALESCE(pg_sequence_last_value(s.seq), 0)) + 1, false)"
                f" FROM (SELECT CAST(pg_get_serial_sequence('{t}', 'id') AS regclass)"
                " AS seq) AS s"
            )
        )


# The tables this script populates. roms_metadata and sibling_roms are views.
SEEDED_TABLES = (
    "play_sessions",
    "device_save_sync",
    "sync_sessions",
    "client_tokens",
    "collections_roms",
    "smart_collections",
    "collections",
    "rom_notes",
    "rom_user",
    "screenshots",
    "snapshots",
    "states",
    "saves",
    "track_meta",
    "rom_files",
    "roms",
    "firmware",
    "devices",
    "users",
    "platforms",
)


def _seed_tables(conn: Connection) -> list[str]:
    """The seeded tables plus every table whose foreign keys lead to one of them."""
    from sqlalchemy import inspect

    inspector = inspect(conn)
    referrers: dict[str, set[str]] = {}
    for table in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(table):
            referrers.setdefault(fk["referred_table"], set()).add(table)

    tables = set(SEEDED_TABLES)
    pending = list(tables)
    while pending:
        for table in referrers.get(pending.pop(), set()) - tables:
            tables.add(table)
            pending.append(table)
    return sorted(tables)


def _wipe(conn: Connection, postgresql: bool) -> None:
    """Empty the seeded tables with TRUNCATE, far faster than DELETE on a big library."""
    from sqlalchemy import inspect, text

    # TRUNCATE skips ON DELETE CASCADE, so the tables a cascade would have
    # emptied are truncated too.
    tables = _seed_tables(conn)
    print("Wiping existing rows from %d tables..." % len(tables))
    # nosec B608 - table names come from the database's own catalog, not user input
    if postgresql:
        conn.execute(text(f"TRUNCATE {', '.join(tables)}"))  # nosec B608
        return
    if is_sqlite(conn):
        ordered = inspect(conn).get_sorted_table_and_fkc_names()
        for table, _ in reversed(ordered):
            if table in tables:
                conn.execute(text(f"DELETE FROM {table}"))  # nosec B608
        return
    conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for t in tables:
            conn.execute(text(f"TRUNCATE TABLE {t}"))  # nosec B608
    finally:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


def _analyze(postgresql: bool) -> None:
    """Refresh the planner statistics, which bulk inserts leave stale."""
    from sqlalchemy import text

    started = time.time()
    with sync_engine.connect() as conn:
        tables = _seed_tables(conn)
        print(f"Analyzing {len(tables)} tables...", flush=True)
        # nosec B608 - table names come from the database's own catalog, not user input
        if postgresql:
            conn.execute(text(f"ANALYZE {', '.join(tables)}"))  # nosec B608
        elif is_sqlite(conn):
            for table in tables:
                conn.execute(text(f"ANALYZE {table}"))  # nosec B608
        else:
            # MariaDB and MySQL answer with a status row per table.
            conn.execute(
                text(f"ANALYZE TABLE {', '.join(tables)}")
            ).fetchall()  # nosec B608
        conn.commit()
    print(f"  analyzed in {time.time() - started:.1f}s")


if __name__ == "__main__":
    raise SystemExit(main())
