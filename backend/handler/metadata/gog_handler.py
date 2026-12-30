import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from pathlib import PurePosixPath
from typing import Final, NotRequired, TypedDict

from fastapi import HTTPException, status

from adapters.services.gog import GogService
from adapters.services.gog_types import (
    GogCatalogProduct,
    GogGame,
    GogGamesdbRelease,
)
from config import GOG_API_ENABLED
from config.config_manager import MetadataMediaType
from logger.logger import log
from models.rom import Rom, RomFile
from utils.datetime import parse_utc_timestamp
from utils.html_text import html_to_text
from utils.platform_slugs import PC_PLATFORMS

from .base_handler import (
    BaseRom,
    CoverResult,
    MetadataHandler,
    RelatedGame,
    provider_tag_regex,
    sequel_numbers,
    store_cover_resource,
    tag_id_from_filename,
)

# The Witcher 3, whose publisher owns GOG, so the product will not go away.
GOG_HEARTBEAT_PRODUCT_ID: Final[int] = 1207664663

# How many catalog products the manual match and cover pickers offer.
GOG_SEARCH_RESULT_LIMIT: Final[int] = 15

# How many titles taken from installer names are searched for one ROM.
GOG_INSTALLER_TITLE_LIMIT: Final[int] = 10

# How many of a product's DLCs are fetched, one request each.
GOG_DLC_LIMIT: Final[int] = 20
_PRODUCT_ID_IN_URL: Final = re.compile(r"/games/(\d+)")
GOG_GAMESDB_PLATFORM: Final[str] = "gog"

# The sizes the catalog serves the portrait and landscape covers at.
GOG_VERTICAL_COVER_SIZE: Final[tuple[int, int]] = (342, 482)
GOG_HORIZONTAL_COVER_SIZE: Final[tuple[int, int]] = (1600, 740)

# Detects GOG product ID tags in filenames, such as (gog-1207664663).
GOG_TAG_REGEX = provider_tag_regex("gog")

# An installed game carries goggame-<product id>.info in its folder.
GOG_INFO_FILE_REGEX: Final = re.compile(r"^goggame-(\d+)\.info$", re.IGNORECASE)
# A real .info file is a few hundred bytes.
GOG_INFO_FILE_MAX_SIZE: Final[int] = 64 * 1024
# Offline installers named the way GOG names them: setup_<slug>_<version>.exe, and
# gog_<slug>_<version>.sh for older Linux builds. Split parts and patch_ files don't.
GOG_WINDOWS_INSTALLER_REGEX: Final = re.compile(r"^setup_(.+)\.exe$", re.IGNORECASE)
GOG_LINUX_INSTALLER_REGEX: Final = re.compile(r"^gog_(.+)\.sh$", re.IGNORECASE)
# Newer Linux and macOS installers: <slug>_<version>.sh and <slug>_<lang>_<version>.pkg.
# Other publishers use such names too, so a folder title alone can't confirm a match.
GOG_UNMARKED_INSTALLER_REGEX: Final = re.compile(
    r"^(?!dlc_)(.+_v?\d.*)\.(?:sh|pkg)$", re.IGNORECASE
)
# Older macOS builds are disk images named <slug>_<four-part version>.dmg, with no
# title or GOG marker outside their compressed filesystem, so the name is trusted.
GOG_MACOS_DISK_IMAGE_REGEX: Final = re.compile(
    r"^(.+_\d+(?:\.\d+){3})\.dmg$", re.IGNORECASE
)
# A language patch installs on top of the game and names no product of its own.
_LANGUAGE_PATCH: Final = re.compile(r"_language_patch_", re.IGNORECASE)

# The token after a slug in an installer name, when it opens the version: a
# dotted number (1.4, v1.4), a release candidate (rc2), or the first part of a build
# number or date (401776, 2022).
_VERSION_TOKEN: Final = re.compile(r"^(?:v?\d+[.\-]\d|rc\d+$)")
_BUILD_NUMBER_TOKEN: Final = re.compile(r"^\d{4,}$")
_VERSION_PART_TOKEN: Final = re.compile(r"^\d{1,3}$")
# Words that can come before the version (parkitect_version_1.12b3, win.1.0).
_VERSION_WORD_TOKEN: Final = re.compile(
    r"^(?:windows|win(?:\d+)?(?:\..*)?|version|release|update|hotfix|milestone|trunk)$"
)
_SLUG_SEPARATORS: Final = re.compile(r"[_\-]+")
# Newer Linux and macOS names turn an apostrophe into a separator (baldur_s_gate).
_SPLIT_POSSESSIVE: Final = re.compile(r"(?<=[a-z])[_\-]+s(?=[_\-]|$)")
# macOS installers put a language between the slug and the version
# (dungeon_keeper_2_enUS_1_7_.pkg), sometimes followed by "gog". Codes are lowercase.
GOG_INSTALLER_LANGUAGES: Final = frozenset(
    {
        "ar",
        "cs",
        "cz",
        "da",
        "de",
        "en",
        "es",
        "fi",
        "fr",
        "hu",
        "it",
        "ja",
        "ko",
        "nb",
        "nl",
        "no",
        "pl",
        "pt",
        "ru",
        "sv",
        "th",
        "tr",
        "uk",
        "zh",
        "arar",
        "cscz",
        "dadk",
        "dede",
        "enus",
        "engb",
        "eses",
        "esmx",
        "fifi",
        "frfr",
        "huhu",
        "itit",
        "jajp",
        "kokr",
        "nbno",
        "nlnl",
        "plpl",
        "ptbr",
        "ptpt",
        "roro",
        "ruru",
        "svse",
        "thth",
        "trtr",
        "ukua",
        "zhhans",
        "zhhant",
        "english",
        "german",
        "french",
        "spanish",
        "italian",
        "polish",
        "russian",
    }
)
_GOG_INSTALLER_MARK: Final[str] = "gog"
# Installer names spell a trademark sign as "tm" (dungeon_keepertm_2).
_TRADEMARK_LETTERS: Final = re.compile(r"(?<=\w{3})tm\b")
# After a language, a version may be written with underscores (1_7_, v2_01).
_UNDERSCORED_VERSION_TOKEN: Final = re.compile(r"^v?\d")

# Trailing words that name an edition of the same game, not a different one.
_EDITION_SUFFIX: Final = re.compile(
    r"\s+(?:edition|game of the year|goty|complete|deluxe|definitive|enhanced"
    r"|ultimate|gold|special|directors cut|base)$"
)

_ENHANCED: Final[str] = "enhanced"

# Installers drop apostrophes that store titles keep ("Dragons Dogma").
_APOSTROPHES: Final = re.compile(r"['’]")
_TRADEMARK_SIGNS: Final = re.compile(r"\s*[™®©]")
# Installer and store titles disagree on a trailing "(1994)" or "(German)", on
# numerals ("Syberia 2", "Syberia II"), on "+" against "and", and on a possessive 's.
_TRAILING_PARENTHETICAL: Final = re.compile(r"\s*\([^()]*\)\s*$")
_POSSESSIVE: Final = re.compile(r"['’]s\b", re.IGNORECASE)
_AMPERSAND_OR_PLUS: Final = re.compile(r"\s+[&+]\s+")
# "I" is left alone: it is also a word.
_ROMAN_NUMERALS: Final[dict[str, str]] = {
    roman: str(value)
    for value, roman in enumerate(
        "ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(),
        start=2,
    )
}
_IMAGE_FORMATTER: Final = "_{formatter}"

# GOG feature IDs mapped onto the game-mode vocabulary the other providers use.
GOG_FEATURE_GAME_MODES: Final[dict[str, str]] = {
    "single": "Single player",
    "multi": "Multiplayer",
    "galaxy_multiplayer": "Multiplayer",
    "coop": "Co-operative",
}

# ESRB category names as GOG spells them, mapped onto the board's rating codes.
GOG_ESRB_CODES: Final[dict[str, str]] = {
    "Early Childhood": "EC",
    "Everyone": "E",
    "Everyone 10+": "E10",
    "Teen": "T",
    "Mature 17+": "M",
    "Adults Only 18+": "AO",
}


class GogAgeRating(TypedDict):
    category: str
    rating: str


class GogMetadata(TypedDict):
    # Shared keys keep the other providers' names and shapes, so the UI reads
    # GOG through the same components.
    first_release_date: NotRequired[int]
    genres: NotRequired[list[str]]
    franchises: NotRequired[list[str]]
    companies: NotRequired[list[str]]
    publishers: NotRequired[list[str]]
    developers: NotRequired[list[str]]
    game_modes: NotRequired[list[str]]
    age_ratings: NotRequired[list[GogAgeRating]]
    youtube_video_id: NotRequired[str]
    # The gamesdb critic score, 0-100.
    total_rating: NotRequired[float]
    dlcs: NotRequired[list[RelatedGame]]
    logo_url: NotRequired[str]
    # Set only when logos are among the media to download; None when it failed.
    logo_path: NotRequired[str | None]
    # GOG-specific extras.
    features: NotRequired[list[str]]
    store_url: NotRequired[str]


class GogRom(BaseRom):
    gog_id: int | None
    gog_metadata: NotRequired[GogMetadata]


class _Installer(TypedDict):
    file: RomFile
    # The name without its setup_ or gog_ prefix, which starts with the
    # product's slug.
    stem: str
    # Whether the name alone marks the installer as GOG's.
    marked: bool


def _clean_title(title: str) -> str:
    return _TRADEMARK_SIGNS.sub("", title).strip()


def _without_trailing_brackets(title: str) -> str:
    while (stripped := _TRAILING_PARENTHETICAL.sub("", title)) != title:
        title = stripped
    return title


def _full_size_image(url: str) -> str:
    """A catalog image URL at its original size, without the size placeholder."""
    return url.replace(_IMAGE_FORMATTER, "")


def _gamesdb_summary(release: GogGamesdbRelease | None) -> str:
    """The release's short blurb, or the game's when the release has none."""
    if not release:
        return ""
    for text in (release.get("summary"), (release.get("game") or {}).get("summary")):
        if text and (summary := html_to_text(text.get("*"))):
            return summary
    return ""


def _related_game(game: GogGame) -> RelatedGame:
    product = game["_embedded"]["product"]
    store = game["_links"].get("store")
    box_art = game["_links"].get("boxArtImage")
    return RelatedGame(
        id=product["id"],
        name=_clean_title(product["title"]),
        slug=store["href"].rstrip("/").rpartition("/")[2] if store else "",
        type="dlc",
        cover_url=box_art["href"] if box_art else "",
    )


def _record_logo_path(rom: Rom, metadata: GogMetadata) -> None:
    """Point the metadata at the rom's logo file, which the scan then downloads."""
    from handler.filesystem import fs_resource_handler
    from handler.metadata.ss_handler import get_preferred_media_types

    if MetadataMediaType.LOGO in get_preferred_media_types():
        folder = fs_resource_handler.get_media_resources_path(
            rom.platform_id, rom.id, MetadataMediaType.LOGO
        )
        metadata["logo_path"] = f"{folder}/logo.png"


def _depth(rom_file: RomFile) -> int:
    return len(PurePosixPath(rom_file.file_path).parts)


def _slug_tokens(value: str) -> list[str]:
    value = _SPLIT_POSSESSIVE.sub("s", value.lower())
    return [token for token in _SLUG_SEPARATORS.split(value) if token]


def _can_follow_slug(tokens: list[str]) -> bool:
    """Whether `tokens` can follow a slug: a version, a language or nothing."""
    if not tokens or _VERSION_TOKEN.match(tokens[0]):
        return True
    if _VERSION_WORD_TOKEN.match(tokens[0]):
        return True
    # A year in the title (anno_1404_gold_edition) reads like a build number or a
    # date, so one counts only when nothing but numbers and a "(build)" follow it.
    if _BUILD_NUMBER_TOKEN.match(tokens[0]) and all(
        token.isdigit() or token.startswith("(") for token in tokens[1:]
    ):
        return True
    # Newer Linux builds write version 1.6.12, build 35269, as 1_6_12_35269.
    if _BUILD_NUMBER_TOKEN.match(tokens[-1]) and all(
        map(_UNDERSCORED_VERSION_TOKEN.match, tokens)
    ):
        return True
    # A note can sit between the two (bastion_1_0_1747_initial_test_33876).
    if _BUILD_NUMBER_TOKEN.match(tokens[-1]) and all(
        map(_VERSION_PART_TOKEN.match, tokens[:2])
    ):
        return True
    rest = tokens[1:] if tokens[0] in GOG_INSTALLER_LANGUAGES else tokens
    if rest[:1] == [_GOG_INSTALLER_MARK]:
        rest = rest[1:]
    if len(rest) == len(tokens):
        return False
    return not rest or bool(_UNDERSCORED_VERSION_TOKEN.match(rest[0]))


def _slug_starts_installer(slug: str, installer_stem: str) -> bool:
    """Whether an installer is named after `slug`, with its version right after."""
    slug_tokens = _slug_tokens(slug)
    stem_tokens = _slug_tokens(installer_stem)
    if not slug_tokens or stem_tokens[: len(slug_tokens)] != slug_tokens:
        return False
    return _can_follow_slug(stem_tokens[len(slug_tokens) :])


def _split_installer_stem(stem: str) -> tuple[str, bool]:
    """The title in an installer's slug, and whether a version or language follows it."""
    tokens = _slug_tokens(stem)
    end = next(
        (end for end in range(1, len(tokens)) if _can_follow_slug(tokens[end:])),
        len(tokens),
    )
    title = _TRADEMARK_LETTERS.sub("", " ".join(tokens[:end]))
    return title, end < len(tokens)


def _cut_off_sequel(stem: str, sequels: set[int]) -> int | None:
    """The number in `sequels` that `_split_installer_stem` read as a version's start."""
    title, _ = _split_installer_stem(stem)
    version = _slug_tokens(stem)[len(title.split()) :]
    if version and version[0].isdecimal() and int(version[0]) in sequels:
        return int(version[0])
    return None


def _without_unnamed_enhanced(
    stem: str, products: list[GogCatalogProduct]
) -> list[GogCatalogProduct]:
    """`products` without the Enhanced Editions that the installer doesn't name."""
    # GOG sells an Enhanced Edition as a separate game from the original.
    if _ENHANCED in _slug_tokens(stem):
        return products
    return [
        product for product in products if _ENHANCED not in product["title"].lower()
    ]


def extract_gog_metadata(
    game: GogGame, release: GogGamesdbRelease | None = None
) -> GogMetadata:
    """Extract metadata from a GOG product payload and its gamesdb release."""
    metadata = GogMetadata()
    embedded = game["_embedded"]

    release_date = embedded["product"].get("globalReleaseDate")
    # Keep only the date, so a midnight in a European offset stays on its day.
    timestamp = parse_utc_timestamp((release_date or "")[:10], ("%Y-%m-%d",))
    if timestamp is not None:
        metadata["first_release_date"] = timestamp

    genres = [tag["name"] for tag in embedded.get("tags", []) if tag.get("name")]
    if genres:
        metadata["genres"] = genres

    series = embedded.get("series")
    if series and series.get("name"):
        metadata["franchises"] = [series["name"]]

    developers = [dev["name"] for dev in embedded.get("developers", []) if dev["name"]]
    publisher = embedded.get("publisher")
    publishers = [publisher["name"]] if publisher and publisher["name"] else []
    if developers:
        metadata["developers"] = developers
    if publishers:
        metadata["publishers"] = publishers
    # dict.fromkeys dedupes while keeping developers ahead of publishers.
    companies = list(dict.fromkeys(developers + publishers))
    if companies:
        metadata["companies"] = companies

    features = embedded.get("features", [])
    game_modes = list(
        dict.fromkeys(
            mode
            for feature in features
            if (mode := GOG_FEATURE_GAME_MODES.get(feature["id"]))
        )
    )
    if game_modes:
        metadata["game_modes"] = game_modes
    feature_names = [feature["name"] for feature in features if feature["name"]]
    if feature_names:
        metadata["features"] = feature_names

    age_ratings: list[GogAgeRating] = []
    esrb = embedded.get("esrbRating")
    if esrb and (code := GOG_ESRB_CODES.get(esrb["category"]["name"])):
        age_ratings.append(GogAgeRating(category="ESRB", rating=code))
    for board, rating in (
        ("PEGI", embedded.get("pegiRating")),
        ("USK", embedded.get("uskRating")),
    ):
        if rating:
            age_ratings.append(
                GogAgeRating(category=board, rating=str(rating["ageRating"]))
            )
    if age_ratings:
        metadata["age_ratings"] = age_ratings

    youtube_video_id = next(
        (
            video["videoId"]
            for video in embedded.get("videos", [])
            if video.get("provider") == "youtube" and video.get("videoId")
        ),
        None,
    )
    if youtube_video_id:
        metadata["youtube_video_id"] = youtube_video_id

    store = game["_links"].get("store")
    if store and store["href"]:
        metadata["store_url"] = store["href"]

    logo = game["_links"].get("logo")
    if logo and logo["href"]:
        metadata["logo_url"] = logo["href"]

    critic_score = ((release or {}).get("game") or {}).get("aggregated_rating")
    if critic_score is not None:
        metadata["total_rating"] = critic_score

    return metadata


async def _unless_unavailable[T](request: Awaitable[T | None], what: str) -> T | None:
    """Await a secondary request, so a GOG outage drops its data, not the match."""
    try:
        return await request
    except HTTPException as exc:
        if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            raise
        log.warning("Skipping GOG %s: %s", what, exc.detail)
        return None


class GogHandler(MetadataHandler):
    """Handler for the GOG store, matched through the offline installers it builds."""

    def __init__(self) -> None:
        self.gog_service = GogService()

    @classmethod
    def is_enabled(cls) -> bool:
        return GOG_API_ENABLED

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            return await self.gog_service.get_game(GOG_HEARTBEAT_PRODUCT_ID) is not None

        return await self._heartbeat("GOG API", probe)

    async def get_rom(self, rom: Rom, fs_name: str, files: Sequence[RomFile]) -> GogRom:
        """Match a ROM to a GOG product by tag, installed files, title or installer name.

        Args:
            rom: The ROM the match is for, whose media folder the logo goes in.
            fs_name: The ROM's file or folder name; each of its title aliases is
                searched too.
            files: The ROM's files, searched for a GOG installer or installed game.

        Returns:
            The match, with no `gog_id` when nothing matches.
        """
        from handler.filesystem import fs_rom_handler

        if not self.is_enabled():
            return GogRom(gog_id=None)

        gog_id = tag_id_from_filename(
            GOG_TAG_REGEX, fs_name
        ) or await self._installed_id(files)
        if gog_id is not None:
            return await self.get_rom_by_id(rom, gog_id)

        # Only a folder with a GOG installer is searched, and only its shallowest
        # installers, so DLC folders are skipped.
        installers = self._find_installers(files)
        installers = [
            installer
            for installer in installers
            if _depth(installer["file"]) == _depth(installers[0]["file"])
        ]
        if not installers:
            return GogRom(gog_id=None)

        titles = dict.fromkeys(
            _clean_title(fs_rom_handler.get_file_name_with_no_tags(name))
            for name in (fs_name, *fs_rom_handler.get_title_file_names(fs_name))
        )
        folder_titles = set(titles)
        sequels = {
            number for title in folder_titles for number in sequel_numbers(title)
        }
        # The folder's titles come first, since a slug drops punctuation.
        slug_titles = dict.fromkeys(
            _split_installer_stem(installer["stem"])[0] for installer in installers
        )
        editionless_titles: set[str] = set()
        for slug_title in list(slug_titles)[:GOG_INSTALLER_TITLE_LIMIT]:
            titles.setdefault(slug_title)
            # The catalog search can miss a game when the term includes its edition.
            edition_key = self._edition_key(slug_title)
            if edition_key != self._title_key(slug_title) and edition_key not in titles:
                titles[edition_key] = None
                editionless_titles.add(edition_key)
        searched: set[str] = set()
        for title in titles:
            # Only case is ignored: the catalog finds "hollow knight" but not
            # "hollow_knight".
            term = title.lower()
            if not term or term in searched:
                continue
            searched.add(term)
            products = await self.gog_service.search_products(title)
            # Every installer is checked, since a DLC installer can sit beside the
            # base game's.
            for installer in installers:
                stem = installer["stem"]
                candidates = products
                # A lone file's title holds its version, so it confirms no sequel.
                if (
                    installer["file"].file_name != fs_name
                    and (sequel := _cut_off_sequel(stem, sequels)) is not None
                ):
                    candidates = [
                        product
                        for product in products
                        if sequel
                        in sequel_numbers(f"{product['title']} {product['slug']}")
                    ]
                product = None
                # A title cut from the slug can lack its sequel number, so the
                # whole slug is compared before it.
                if not installer["marked"] or title not in folder_titles:
                    product = self._pick_named_product(stem, candidates)
                if not product and installer["marked"]:
                    if title not in folder_titles:
                        candidates = _without_unnamed_enhanced(stem, candidates)
                    product = self._pick_product(
                        title,
                        stem,
                        candidates,
                        # "Pharaoh Gold" is not "Pharaoh: A New Era".
                        match_part=title not in editionless_titles,
                    )
                if product:
                    log.debug(
                        "Found GOG match for '%s' -> '%s'", title, product["title"]
                    )
                    return await self.get_rom_by_id(rom, int(product["id"]))

        log.debug("No GOG match found for '%s'", fs_name)
        return GogRom(gog_id=None)

    async def get_rom_by_id(self, rom: Rom | None, gog_id: int) -> GogRom:
        """Build a ROM from a known GOG product ID.

        Args:
            rom: The ROM the match is for, or None for a match candidate, which
                fetches no DLCs and downloads no media.
            gog_id: The GOG product ID.
        """
        if not self.is_enabled():
            return GogRom(gog_id=None)

        game, release = await asyncio.gather(
            self.gog_service.get_game(gog_id),
            _unless_unavailable(
                self.gog_service.get_gamesdb_release(gog_id),
                f"gamesdb release {gog_id}",
            ),
        )
        if not game:
            log.debug("Could not find GOG product %s", gog_id)
            return GogRom(gog_id=None)

        gog_rom = self._build_rom(game, release)
        metadata = gog_rom["gog_metadata"]
        # A candidate's DLCs never reach the match picker, and cost a request each.
        dlcs = await self._dlcs(game, release) if rom else []
        if dlcs:
            metadata["dlcs"] = dlcs
        if rom and metadata.get("logo_url"):
            _record_logo_path(rom, metadata)
        return gog_rom

    async def _dlcs(
        self, game: GogGame, release: GogGamesdbRelease | None
    ) -> list[RelatedGame]:
        """The product's content DLCs, without goodies such as soundtracks."""
        dlc_ids = [
            int(match.group(1))
            for link in game["_links"].get("isRequiredByGames", [])
            if (match := _PRODUCT_ID_IN_URL.search(link["href"]))
        ]
        # gamesdb also lists retired products, so the store's list leads.
        refs = release.get("dlcs") if release else None
        if refs is not None:
            content_ids = {
                ref["external_id"]
                for ref in refs
                if ref["platform_id"] == GOG_GAMESDB_PLATFORM
            }
            dlc_ids = [dlc_id for dlc_id in dlc_ids if str(dlc_id) in content_ids]

        dlcs = await asyncio.gather(
            *(
                _unless_unavailable(
                    self.gog_service.get_game(dlc_id), f"DLC product {dlc_id}"
                )
                for dlc_id in dlc_ids[:GOG_DLC_LIMIT]
            )
        )
        return [
            _related_game(dlc)
            for dlc in dlcs
            if dlc
            # Without gamesdb, the installable flag is the best goodies filter,
            # though it also drops DLC that ships inside the base game's updates.
            and (
                refs is not None
                or dlc["_embedded"]["product"].get("isInstallable") is not False
            )
        ]

    async def get_matched_rom_by_id(self, gog_id: int, platform_slug: str) -> GogRom:
        """Manual match by GOG product ID, skipped for non-PC platforms."""
        if platform_slug not in PC_PLATFORMS:
            return GogRom(gog_id=None)
        return await self.get_rom_by_id(None, gog_id)

    async def _search_products(self, search_term: str) -> list[GogCatalogProduct]:
        if not self.is_enabled() or not search_term:
            return []
        return await self.gog_service.search_products(
            search_term, limit=GOG_SEARCH_RESULT_LIMIT
        )

    async def get_matched_roms_by_name(
        self, search_term: str, platform_slug: str
    ) -> list[GogRom]:
        """Manual match candidates from the catalog search, refetched by ID once one is picked."""
        if platform_slug not in PC_PLATFORMS:
            return []
        products = await self._search_products(search_term)
        return [
            GogRom(
                gog_id=int(product["id"]),
                name=_clean_title(product["title"]),
                url_cover=product.get("coverVertical", ""),
            )
            for product in products
        ]

    async def get_details(self, search_term: str) -> list[CoverResult]:
        """Store covers for the manual cover search, one entry per product."""
        products = await self._search_products(search_term)
        results: list[CoverResult] = []
        for product in products:
            resources = [
                store_cover_resource(url, size)
                for url, size in (
                    (product.get("coverVertical"), GOG_VERTICAL_COVER_SIZE),
                    (product.get("coverHorizontal"), GOG_HORIZONTAL_COVER_SIZE),
                )
                if url
            ]
            if resources:
                results.append(
                    CoverResult(
                        name=_clean_title(product["title"]), resources=resources
                    )
                )
        return results

    @staticmethod
    async def _installed_id(files: Sequence[RomFile]) -> int | None:
        """The product ID of an installed game, from its goggame-<id>.info file."""
        from handler.filesystem import fs_rom_handler

        infos = sorted(
            (
                (_depth(rom_file), int(match.group(1)), rom_file)
                for rom_file in files
                if (match := GOG_INFO_FILE_REGEX.match(rom_file.file_name))
            ),
            key=lambda info: info[:2],
        )
        if not infos:
            return None
        top = [
            (gog_id, rom_file)
            for depth, gog_id, rom_file in infos
            if depth == infos[0][0]
        ]
        if len(top) > 1:
            # Installed DLC drops its own .info beside the game's; only the
            # game's names itself as the root.
            for gog_id, rom_file in top:
                info = await asyncio.to_thread(
                    fs_rom_handler.read_small_json, rom_file, GOG_INFO_FILE_MAX_SIZE
                )
                if (
                    isinstance(info, dict)
                    and str(info.get("gameId")) == str(gog_id)
                    and info.get("rootGameId") == info.get("gameId")
                ):
                    return gog_id
        return top[0][0]

    @staticmethod
    def _find_installers(files: Sequence[RomFile]) -> list[_Installer]:
        """Files named like a GOG installer, shallowest first."""
        marked: list[_Installer] = []
        unmarked: list[_Installer] = []
        for rom_file in files:
            name = rom_file.file_name
            if _LANGUAGE_PATCH.search(name):
                continue
            if match := (
                GOG_WINDOWS_INSTALLER_REGEX.match(name)
                or GOG_LINUX_INSTALLER_REGEX.match(name)
                or GOG_MACOS_DISK_IMAGE_REGEX.match(name)
            ):
                marked.append(_Installer(file=rom_file, stem=match[1], marked=True))
            elif (match := GOG_UNMARKED_INSTALLER_REGEX.match(name)) and (
                _split_installer_stem(match[1])[1]
            ):
                unmarked.append(_Installer(file=rom_file, stem=match[1], marked=False))
        # An unmarked name could be another publisher's, so a marked one wins.
        return sorted(
            marked or unmarked,
            key=lambda installer: (
                _depth(installer["file"]),
                installer["file"].file_name,
            ),
        )

    def _title_key(self, title: str) -> str:
        """A title normalized for comparison against store titles."""
        return self.normalize_search_term(_APOSTROPHES.sub("", title))

    def _loose_key(self, title: str) -> str:
        """A title key that also ignores trailing brackets, numeral style, "+"
        against "and", and possessives."""
        title = _without_trailing_brackets(_clean_title(title))
        title = _AMPERSAND_OR_PLUS.sub(" and ", _POSSESSIVE.sub("", title))
        return " ".join(
            _ROMAN_NUMERALS.get(word, word) for word in self._title_key(title).split()
        )

    def _edition_key(self, title: str) -> str:
        """A loose title key with its trailing edition words removed."""
        title = self._loose_key(title)
        while (stripped := _EDITION_SUFFIX.sub("", title)) != title:
            title = stripped
        return title

    @staticmethod
    def _title_match(
        title: str, products: list[GogCatalogProduct], key: Callable[[str], str]
    ) -> GogCatalogProduct | None:
        """The first product whose title has the same `key` as `title`."""
        wanted = key(title)
        return next(
            (product for product in products if key(product["title"]) == wanted), None
        )

    @staticmethod
    def _slug_match(
        installer_stem: str, products: list[GogCatalogProduct]
    ) -> GogCatalogProduct | None:
        """The product with the longest slug that the installer is named after."""
        return max(
            (
                product
                for product in products
                if _slug_starts_installer(product["slug"], installer_stem)
            ),
            key=lambda product: len(product["slug"]),
            default=None,
        )

    def _pick_named_product(
        self, installer_stem: str, products: list[GogCatalogProduct]
    ) -> GogCatalogProduct | None:
        """The product whose slug or exact title the installer is named after."""
        if slug_match := self._slug_match(installer_stem, products):
            return slug_match
        # A store slug can differ from the installer's (FTL's is faster_than_light).
        slug_title, _ = _split_installer_stem(installer_stem)
        return self._title_match(slug_title, products, self._title_key)

    def _pick_product(
        self,
        title: str,
        installer_stem: str,
        products: list[GogCatalogProduct],
        *,
        match_part: bool = True,
    ) -> GogCatalogProduct | None:
        """Return the product matched by exact title, installer slug, loose title or
        edition-free title, in that order, or else, with `match_part`, the only one
        whose part around a colon matches."""
        # No fuzzy fallback: it scores a sequel (Darkest Dungeon II) as high as the game.
        if match := (
            self._title_match(title, products, self._title_key)
            or self._slug_match(installer_stem, products)
            or self._title_match(title, products, self._loose_key)
            or self._title_match(title, products, self._edition_key)
        ):
            return match
        if not match_part:
            return None

        # Older installers drop the subtitle or series ("Demon Stone" for "Forgotten
        # Realms: Demon Stone"); two products sharing that part make it ambiguous.
        loose_key = self._loose_key(title)
        part_matches = [
            product
            for product in products
            if ":" in product["title"]
            and loose_key
            in {self._loose_key(part) for part in product["title"].split(":", 1)}
        ]
        return part_matches[0] if len(part_matches) == 1 else None

    def _build_rom(self, game: GogGame, release: GogGamesdbRelease | None) -> GogRom:
        product = game["_embedded"]["product"]
        rom = GogRom(
            gog_id=product["id"],
            name=_clean_title(product["title"]),
            url_screenshots=[
                _full_size_image(screenshot["_links"]["self"]["href"])
                for screenshot in game["_embedded"].get("screenshots", [])
            ],
            gog_metadata=extract_gog_metadata(game, release),
        )

        box_art = game["_links"].get("boxArtImage")
        if box_art and box_art["href"]:
            rom["url_cover"] = box_art["href"]

        # The store description is the full sales page; gamesdb has the blurb.
        summary = _gamesdb_summary(release) or html_to_text(game.get("description"))
        if summary:
            rom["summary"] = summary

        return rom
