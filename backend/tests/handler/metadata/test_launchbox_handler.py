"""
Tests for the LaunchBox metadata handler.

Covers:
  - utils.py:         pure utility functions
  - platforms.py:     platform slug resolution
  - local_source.py:  LocalSource (local XML parsing + Redis index cache)
  - remote_source.py: RemoteSource (Redis metadata lookups)
  - handler.py:       LaunchboxHandler orchestration
"""

from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from anyio import Path as AnyioPath
from defusedxml import ElementTree as ET

from handler.lookup.dump_store import _ZSTD_MAGIC, encode
from handler.metadata.launchbox_handler.handler import LaunchboxHandler
from handler.metadata.launchbox_handler.local_source import LocalSource
from handler.metadata.launchbox_handler.media import (
    _get_box_art,
    _get_cover,
    _get_video,
    _select_remote_cover,
    build_launchbox_metadata,
    build_rom,
    populate_rom_specific_paths,
    remote_media_req,
    rom_region_shortcodes,
)
from handler.metadata.launchbox_handler.platforms import get_platform
from handler.metadata.launchbox_handler.remote_source import RemoteSource
from handler.metadata.launchbox_handler.types import (
    LAUNCHBOX_FILES_TABLE,
    LAUNCHBOX_FOLDED_NAME_TABLE,
    LAUNCHBOX_IMAGE_TABLE,
    LAUNCHBOX_MAME_TABLE,
    LAUNCHBOX_METADATA_STORE,
    LAUNCHBOX_METADATA_TABLE,
    LAUNCHBOX_NAME_TABLE,
    LaunchboxImage,
    LaunchboxMetadata,
    MediaRequest,
)
from handler.metadata.launchbox_handler.utils import (
    coalesce,
    deinvert_article,
    fold_title,
    launchbox_region_to_shortcode,
    parse_playmode,
    parse_release_date,
    sanitize_filename,
)
from tasks.scheduled.update_launchbox_metadata import _import_metadata

# ---------------------------------------------------------------------------
# Sample XML that mirrors a real LaunchBox platform file
# ---------------------------------------------------------------------------

SAMPLE_NES_XML = """\
<?xml version="1.0"?>
<LaunchBox>
  <Game>
    <Title>Super Mario Bros.</Title>
    <ApplicationPath>Games\\NES\\super mario bros..nes</ApplicationPath>
    <DatabaseID>1234</DatabaseID>
    <Developer>Nintendo</Developer>
    <Publisher>Nintendo</Publisher>
    <Genre>Platformer</Genre>
    <ReleaseDate>1985-09-13T00:00:00</ReleaseDate>
    <MaxPlayers>2</MaxPlayers>
    <Region>North America</Region>
    <VideoUrl>https://www.youtube.com/watch?v=dQw4w9WgXcQ</VideoUrl>
    <CommunityStarRating>4.5</CommunityStarRating>
    <CommunityStarRatingTotalVotes>1000</CommunityStarRatingTotalVotes>
  </Game>
  <Game>
    <Title>Mega Man 2</Title>
    <ApplicationPath>Games\\NES\\Mega Man 2.nes</ApplicationPath>
    <DatabaseID>5678</DatabaseID>
    <Developer>Capcom</Developer>
    <Publisher>Capcom</Publisher>
    <Genre>Platformer;Action</Genre>
  </Game>
</LaunchBox>
"""

SAMPLE_N64_XML = """\
<?xml version="1.0"?>
<LaunchBox>
  <Game>
    <Title>Mario Kart 64</Title>
    <ApplicationPath>Games\\Nintendo 64\\Mario Kart 64 (USA).z64</ApplicationPath>
    <DatabaseID>266</DatabaseID>
  </Game>
</LaunchBox>
"""


REMOTE_ENTRY = {
    "DatabaseID": "1234",
    "Name": "Super Mario Bros.",
    "Platform": "Nintendo Entertainment System",
    "Overview": "Jump and run platformer by Nintendo.",
    "MaxPlayers": "2",
    "ReleaseDate": "1985-09-13T00:00:00",
    "Developer": "Nintendo",
    "Publisher": "Nintendo",
    "Genres": "Platformer",
    "ESRB": "E - Everyone",
    "CommunityRating": "4.5",
    "CommunityRatingCount": "1000",
}

REMOTE_IMAGES = [
    {
        "FileName": "covers/super-mario-bros-front.png",
        "Type": "Box - Front",
        "Region": "North America",
    },
    {
        "FileName": "screens/super-mario-bros-1.png",
        "Type": "Screenshot - Gameplay",
        "Region": "",
    },
]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def platforms_dir(tmp_path: Path) -> Path:
    """Return a temporary Platforms directory (mirrors LaunchBox layout)."""
    d = tmp_path / "Data" / "Platforms"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def nes_xml(platforms_dir: Path) -> Path:
    """Write a sample NES XML to the temporary platforms dir."""
    xml_file = platforms_dir / "Nintendo Entertainment System.xml"
    xml_file.write_text(SAMPLE_NES_XML)
    return xml_file


@pytest.fixture
def n64_xml(platforms_dir: Path) -> Path:
    """Write a sample N64 XML whose game points at an unzipped ROM."""
    xml_file = platforms_dir / "Nintendo 64.xml"
    xml_file.write_text(SAMPLE_N64_XML)
    return xml_file


# ===========================================================================
# TestUtils
# ===========================================================================


class TestSanitizeFilename:
    def test_basic_string(self):
        assert sanitize_filename("Super Mario Bros") == "Super Mario Bros"

    def test_strips_whitespace(self):
        assert sanitize_filename("  Game  ") == "Game"

    def test_replaces_curly_apostrophe(self):
        assert sanitize_filename("Mario\u2019s Game") == "Mario_s Game"

    def test_replaces_colon(self):
        assert sanitize_filename("Game: The Sequel") == "Game_ The Sequel"

    def test_replaces_backslash_and_pipe(self):
        assert sanitize_filename("A|B\\C") == "A_B_C"

    def test_collapses_multiple_spaces(self):
        assert sanitize_filename("A   B") == "A B"

    def test_collapses_multiple_underscores(self):
        assert sanitize_filename("A__B") == "A_B"

    def test_strips_trailing_dot(self):
        assert sanitize_filename("Game.") == "Game"

    def test_empty_string(self):
        assert sanitize_filename("") == ""


class TestCoalesce:
    def test_returns_first_non_empty(self):
        assert coalesce("hello", "world") == "hello"

    def test_skips_none(self):
        assert coalesce(None, "second") == "second"

    def test_skips_blank_string(self):
        assert coalesce("  ", "fallback") == "fallback"

    def test_all_none_returns_none(self):
        assert coalesce(None, None) is None

    def test_strips_result(self):
        assert coalesce("  hello  ") == "hello"


class TestDeinvertArticle:
    """Dump filenames invert leading articles; LaunchBox titles don't."""

    def test_article_before_subtitle(self):
        assert (
            deinvert_article("legend of zelda, the: ocarina of time")
            == "the legend of zelda: ocarina of time"
        )

    def test_article_at_end(self):
        assert deinvert_article("new tetris, the") == "the new tetris"

    def test_indefinite_article(self):
        assert deinvert_article("bug's life, a") == "a bug's life"

    def test_non_english_article(self):
        assert deinvert_article("stadt, die") == "die stadt"

    def test_later_comma_is_not_confused(self):
        assert (
            deinvert_article("adventures of batman, robin, the")
            == "the adventures of batman, robin"
        )

    def test_word_starting_with_an_article_is_not_moved(self):
        assert deinvert_article("grand theft auto, they") is None

    def test_plain_title_returns_none(self):
        assert deinvert_article("super mario 64") is None

    def test_comma_without_article_returns_none(self):
        assert deinvert_article("banjo-kazooie, gruntilda") is None


class TestParseReleaseDate:
    def test_iso_with_timezone_suffix(self):
        ts = parse_release_date("1985-09-13T00:00:00Z")
        assert isinstance(ts, int)
        assert ts > 0

    def test_iso_without_timezone(self):
        ts = parse_release_date("1985-09-13T00:00:00")
        assert isinstance(ts, int)

    def test_plain_date(self):
        ts = parse_release_date("1985-09-13")
        assert isinstance(ts, int)

    def test_none_input(self):
        assert parse_release_date(None) is None

    def test_empty_string(self):
        assert parse_release_date("") is None

    def test_invalid_format(self):
        assert parse_release_date("not-a-date") is None


class TestParsePlaymode:
    def test_cooperative(self):
        assert parse_playmode("Cooperative") is True

    def test_coop(self):
        assert parse_playmode("Coop") is True

    def test_co_op(self):
        assert parse_playmode("Co-op") is True

    def test_single_player(self):
        assert parse_playmode("Single Player") is False

    def test_none(self):
        assert parse_playmode(None) is False

    def test_empty(self):
        assert parse_playmode("") is False


# ===========================================================================
# TestPlatforms
# ===========================================================================


class TestGetPlatform:
    def test_known_slug(self):
        p = get_platform("nes")
        assert p.get("launchbox_id", None) == 27
        assert p.get("name", None) == "Nintendo Entertainment System"
        assert p.get("slug", None) == "nes"

    def test_case_insensitive(self):
        p = get_platform("NES")
        assert p.get("launchbox_id", None) == 27

    def test_unknown_slug_returns_none_id(self):
        p = get_platform("unknown-platform-xyz")
        assert p["launchbox_id"] is None
        assert p.get("slug", None) == "unknown-platform-xyz"

    def test_slug_with_dashes_normalized(self):
        # n64 is registered as UPS.N64 = "n64"
        p = get_platform("n64")
        assert p.get("launchbox_id", None) == 25

    def test_slug_strips_whitespace(self):
        p = get_platform("  nes  ")
        assert p.get("launchbox_id", None) == 27


# ===========================================================================
# TestLocalSource
# ===========================================================================


class TestLocalSource:
    @pytest.fixture
    def source(self) -> LocalSource:
        return LocalSource()

    async def test_platforms_dir_missing_returns_none(self, source: LocalSource):
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            Path("/nonexistent/path/that/does/not/exist"),
        ):
            result = await source.get_rom("game.nes", "nes")
        assert result is None

    async def test_unknown_platform_returns_none(
        self, source: LocalSource, platforms_dir: Path
    ):
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            # "unknown-xyz" has no XML file in platforms_dir
            result = await source.get_rom("game.nes", "unknown-xyz")
        assert result is None

    async def test_xml_file_missing_returns_none(
        self, source: LocalSource, platforms_dir: Path
    ):
        # platforms_dir exists but "Nintendo Entertainment System.xml" is not created
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("game.nes", "nes")
        assert result is None

    async def test_match_by_application_path(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("super mario bros..nes", "nes")

        assert result is not None
        assert result.get("Title", None) == "Super Mario Bros."
        assert result.get("DatabaseID", None) == "1234"

    async def test_match_by_title_stem(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        """Filename stem should match the Title key in the index."""
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            # "Mega Man 2.nes" → stem "Mega Man 2" → title key "mega man 2"
            result = await source.get_rom("Mega Man 2.nes", "nes")

        assert result is not None
        assert result.get("Title", None) == "Mega Man 2"

    async def test_zipped_rom_matches_unzipped_application_path(
        self, source: LocalSource, n64_xml: Path, platforms_dir: Path
    ):
        """A `.zip` library must still match a LaunchBox install pointing at `.z64`."""
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("Mario Kart 64 (USA).zip", "n64")

        assert result is not None
        assert result.get("DatabaseID", None) == "266"

    async def test_other_region_falls_back_to_untagged_stem(
        self, source: LocalSource, n64_xml: Path, platforms_dir: Path
    ):
        """A region the install doesn't carry still resolves to the same game."""
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("Mario Kart 64 (Europe).zip", "n64")

        assert result is not None
        assert result.get("DatabaseID", None) == "266"

    async def test_tagged_filename_matches_clean_title(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        """No-Intro tags must not keep a filename from reaching the Title key."""
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("Mega Man 2 (USA) [!].zip", "nes")

        assert result is not None
        assert result.get("Title", None) == "Mega Man 2"

    async def test_cache_hit_uses_cached_index(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        cached_index = {
            "super mario bros..nes": {"Title": "Cached Entry", "DatabaseID": "9999"}
        }
        source._cache["nes"] = cached_index
        source._mtime["nes"] = (await AnyioPath(nes_xml).stat()).st_mtime_ns

        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            with patch(
                "handler.metadata.launchbox_handler.local_source.ET.parse"
            ) as mock_parse:
                result = await source.get_rom("super mario bros..nes", "nes")
                mock_parse.assert_not_called()

        assert result is not None
        assert result.get("Title", None) == "Cached Entry"

    async def test_xml_parsed_once_across_calls(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        """XML should only be parsed once per platform per LocalSource lifetime."""
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            with patch(
                "handler.metadata.launchbox_handler.local_source.ET.parse",
                wraps=ET.parse,
            ) as mock_parse:
                await source.get_rom("super mario bros..nes", "nes")
                await source.get_rom("Mega Man 2.nes", "nes")
                mock_parse.assert_called_once()

    async def test_parse_error_returns_none(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        await AnyioPath(str(nes_xml)).write_text("<<<not valid xml>>>")

        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("super mario bros..nes", "nes")

        assert result is None

    @pytest.mark.parametrize(
        ("file_name", "expected_id"),
        [
            ("Crime - Punishment (Japan).zip", "1"),
            ("Akumajou Dracula (Japan).zip", "2"),
            ("Akumajo Dracula (Japan).zip", "2"),
            ("Kyuukyokuu (Japan).zip", None),
            # Two games claim the looser form, so neither is picked.
            ("Sorcery (Japan).zip", None),
            ("Shobu One (Japan).zip", None),
        ],
    )
    async def test_loose_title_match(
        self,
        source: LocalSource,
        platforms_dir: Path,
        file_name: str,
        expected_id: str | None,
    ):
        (platforms_dir / "Nintendo Entertainment System.xml").write_text(
            """<LaunchBox>
              <Game><Title>Crime * Punishment</Title><DatabaseID>1</DatabaseID></Game>
              <Game><Title>Akumajō Dracula</Title><DatabaseID>2</DatabaseID></Game>
              <Game><Title>Akumajō Dracula</Title><DatabaseID>2</DatabaseID></Game>
              <Game><Title>Kyūkyoku</Title><DatabaseID>3</DatabaseID></Game>
              <Game><Title>Kyūkyokuu</Title><DatabaseID>4</DatabaseID></Game>
              <Game><Title>Sorcery+</Title><DatabaseID>5</DatabaseID></Game>
              <Game><Title>Sorcery!</Title><DatabaseID>6</DatabaseID></Game>
              <Game><Title>Shōbu: One</Title><DatabaseID>7</DatabaseID></Game>
              <Game><Title>Shobu - One</Title><DatabaseID>8</DatabaseID></Game>
            </LaunchBox>""",
            encoding="utf-8",
        )
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom(file_name, "nes")

            exact = await source.get_rom(file_name, "nes", loose=False)

        assert (result and result["DatabaseID"]) == expected_id
        assert exact is None

    async def test_empty_fs_name_returns_none(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("   ", "nes")

        assert result is None

    async def test_no_match_returns_none(
        self, source: LocalSource, nes_xml: Path, platforms_dir: Path
    ):
        with patch(
            "handler.metadata.launchbox_handler.local_source.LAUNCHBOX_PLATFORMS_DIR",
            platforms_dir,
        ):
            result = await source.get_rom("game_that_does_not_exist.nes", "nes")

        assert result is None


# ===========================================================================
# TestRemoteSource
# ===========================================================================


class TestRemoteSourceGetById:
    @pytest.fixture
    def source(self) -> RemoteSource:
        return RemoteSource()

    async def test_cache_miss_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.get_by_id(1234)
        assert result is None

    async def test_cache_hit_returns_dict(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=REMOTE_ENTRY,
        ):
            result = await source.get_by_id(1234)
        assert result is not None
        assert result.get("Name", None) == "Super Mario Bros."

    async def test_accepts_string_id(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=REMOTE_ENTRY,
        ) as mock_get:
            await source.get_by_id("1234")
        mock_get.assert_called_once_with(LAUNCHBOX_METADATA_TABLE, "1234")


class TestRemoteSourceGetRom:
    @pytest.fixture
    def source(self) -> RemoteSource:
        return RemoteSource()

    async def test_no_cache_returns_none(self, source: RemoteSource):
        result = await source.get_rom("super mario bros.", "nes")
        assert result is None

    async def test_unknown_platform_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.get_rom("game", "unknown-xyz")
        assert result is None

    async def test_name_match_returns_entry(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=REMOTE_ENTRY,
        ):
            result = await source.get_rom("super mario bros.", "nes")
        assert result is not None
        assert result.get("DatabaseID", None) == "1234"

    @pytest.mark.parametrize(
        ("index_key", "file_name"),
        [
            (LAUNCHBOX_NAME_TABLE, "super mario bros."),
            (LAUNCHBOX_FOLDED_NAME_TABLE, "super mario bros"),
        ],
    )
    async def test_title_index_follows_database_id(
        self, source: RemoteSource, index_key: str, file_name: str
    ):
        """A title index hit holds the id of the record, not the record."""

        def side_effect(table, _key):
            if table == index_key:
                return "1234"
            if table == LAUNCHBOX_METADATA_TABLE:
                return REMOTE_ENTRY
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom(file_name, "nes")
        assert result is not None
        assert result.get("Name", None) == "Super Mario Bros."

    async def test_title_index_pointing_at_missing_record(self, source: RemoteSource):
        """A refresh that dropped the record leaves the index pointing nowhere."""

        def side_effect(table, _key):
            if table == LAUNCHBOX_NAME_TABLE:
                return "1234"
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom("super mario bros.", "nes")
        assert result is None

    async def test_reads_a_built_store(self, source: RemoteSource):
        """The records the import compresses are read back through the codec."""
        assert encode(REMOTE_ENTRY).startswith(_ZSTD_MAGIC), "fixture is not compressed"

        with LAUNCHBOX_METADATA_STORE.build() as writer:
            writer.put(
                LAUNCHBOX_NAME_TABLE,
                "super mario bros.:Nintendo Entertainment System",
                "1234",
            )
            writer.put(LAUNCHBOX_METADATA_TABLE, "1234", REMOTE_ENTRY)

        result = await source.get_rom("super mario bros.", "nes")
        assert result is not None
        assert result.get("Name", None) == "Super Mario Bros."

    @pytest.fixture
    def built_store(self) -> None:
        """A store built by the importer from a small dump."""
        dump = """<LaunchBox>
          <Game><DatabaseID>1</DatabaseID><Name>Castlevania</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <Game><DatabaseID>2</DatabaseID><Name>Haunted Castle</Name>
            <Platform>Arcade</Platform></Game>
          <Game><DatabaseID>3</DatabaseID><Name>Mōn</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <Game><DatabaseID>4</DatabaseID><Name>Moon</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <Game><DatabaseID>5</DatabaseID><Name>Boost</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <Game><DatabaseID>6</DatabaseID><Name>First</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <Game><DatabaseID>7</DatabaseID><Name>Second</Name>
            <Platform>Nintendo Entertainment System</Platform></Game>
          <GameAlternateName><DatabaseID>1</DatabaseID>
            <AlternateName>Akumajō Dracula</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>1</DatabaseID>
            <AlternateName>Vampire: Killer</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>2</DatabaseID>
            <AlternateName>Akumajō Dracula</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>6</DatabaseID>
            <AlternateName>Shōbu: One</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>7</DatabaseID>
            <AlternateName>Shobu - One</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>6</DatabaseID>
            <AlternateName>Kyūkyoku</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>7</DatabaseID>
            <AlternateName>Kyūkyokū</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>6</DatabaseID>
            <AlternateName>Soccer</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>7</DatabaseID>
            <AlternateName>Soccer</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>6</DatabaseID>
            <AlternateName>Bo-ost</AlternateName></GameAlternateName>
          <GameAlternateName><DatabaseID>7</DatabaseID>
            <AlternateName>Bo-ost</AlternateName></GameAlternateName>
        </LaunchBox>"""
        with LAUNCHBOX_METADATA_STORE.build() as writer:
            _import_metadata(BytesIO(dump.encode()), writer)

    @pytest.mark.usefixtures("built_store")
    @pytest.mark.parametrize(
        ("search_term", "platform_slug", "expected_id"),
        [
            # Each platform keeps its own game under a shared alternate name.
            ("akumajō dracula", "nes", "1"),
            ("akumajō dracula", "arcade", "2"),
            ("akumajō dracula", "psx", None),
            ("vampire killer", "nes", "1"),
            ("akumajo dracula", "nes", "1"),
            ("akumajou dracula", "nes", "1"),
            ("akumajoo dracula", "arcade", "2"),
            # A closer match wins over the long vowel one.
            ("moon", "nes", "4"),
            ("moun", "nes", "3"),
            # Only a title with a macron is matched by its shortened vowels.
            ("bost", "nes", None),
            # Two games claim the name or its looser form, so neither is picked.
            ("soccer", "nes", None),
            ("shobu one", "nes", None),
            ("kyuukyokuu", "nes", None),
            # A primary name still matches past a shared alternate name.
            ("bo-ost", "nes", "5"),
        ],
    )
    async def test_loose_title_match(
        self,
        source: RemoteSource,
        search_term: str,
        platform_slug: str,
        expected_id: str | None,
    ):
        result = await source.get_rom(search_term, platform_slug)
        assert (result and result["DatabaseID"]) == expected_id

    async def test_inverted_article_match(self, source: RemoteSource):
        """Dump names invert the article, so the de-inverted form is tried too."""
        entry = {"DatabaseID": "161", "Name": "The Legend of Zelda: Ocarina of Time"}
        queried: list[str] = []

        def side_effect(table, key):
            queried.append(key)
            if (
                table == LAUNCHBOX_NAME_TABLE
                and key == "the legend of zelda: ocarina of time:Nintendo 64"
            ):
                return "161"
            if table == LAUNCHBOX_METADATA_TABLE:
                return entry
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom(
                "legend of zelda, the: ocarina of time",
                "n64",
            )

        assert result is not None
        assert result.get("DatabaseID", None) == "161"
        # The literal name is still tried first.
        assert queried[0] == "legend of zelda, the: ocarina of time:Nintendo 64"

    @pytest.mark.parametrize(
        ("search_term", "dump_title"),
        [
            # LaunchBox adds a colon the filename has no room for.
            ("burnout revenge", "Burnout: Revenge"),
            # The dump keeps diacritics a No-Intro filename drops.
            ("asterix at the olympic games", "Astérix at the Olympic Games"),
            # "/" cannot appear in a filename at all.
            ("ac-dc live: rock band track pack", "AC/DC Live: Rock Band Track Pack"),
            # Hyphen against space.
            ("area 51", "Area-51"),
        ],
    )
    async def test_folded_title_match(
        self, source: RemoteSource, search_term: str, dump_title: str
    ):
        """Punctuation-only differences resolve through the folded index."""
        entry = {"DatabaseID": "77", "Name": dump_title}
        folded_field = f"{fold_title(dump_title)}:Sony Playstation 2"

        def side_effect(table, key):
            if table == LAUNCHBOX_FOLDED_NAME_TABLE and key == folded_field:
                return "77"
            if table == LAUNCHBOX_METADATA_TABLE:
                return entry
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom(search_term, "ps2")

        assert result is not None
        assert result.get("DatabaseID", None) == "77"

    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("Burnout: Revenge", "burnoutrevenge"),
            ("Astérix at the Olympic Games", "asterixattheolympicgames"),
            ("AC/DC Live", "acdclive"),
            ("Area-51", "area51"),
            # A title in a non-Latin script keeps its letters. Reducing it to
            # its digits would collide with every other title numbered alike.
            ("三國立志傳2", "三國立志傳2"),
            ("Зона 51", "зона51"),
            # Scripts that build syllables from marks keep them; stripping to
            # alphanumerics alone would spell these titles differently.
            ("हिन्दी गेम", "हिन्दीगेम"),
            ("สนุกเกอร์", "สนุกเกอร์"),
            # Nothing comparable left, so callers must treat it as no key.
            (":: -- ::", ""),
        ],
    )
    def test_fold_title(self, title: str, expected: str):
        assert fold_title(title) == expected

    def test_fold_title_separates_titles_sharing_only_their_digits(self):
        assert fold_title("三國立志傳2") != fold_title("忍者村大战2")

    async def test_folded_match_is_only_tried_after_exact_forms(
        self, source: RemoteSource
    ):
        """Folding discards information, so an exact hit must always win."""
        exact = {"DatabaseID": "1", "Name": "Burnout Revenge"}
        folded = {"DatabaseID": "2", "Name": "Burnout: Revenge"}

        def side_effect(table, key):
            if table == LAUNCHBOX_NAME_TABLE:
                return "1"
            if table == LAUNCHBOX_FOLDED_NAME_TABLE:
                return "2"
            if table == LAUNCHBOX_METADATA_TABLE:
                return exact if key == "1" else folded
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom("burnout revenge", "ps2")

        assert result is not None
        assert result.get("DatabaseID", None) == "1"

    async def test_no_match_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.get_rom("nonexistent game", "nes")
        assert result is None

    async def test_empty_filename_returns_none(self, source: RemoteSource):
        result = await source.get_rom("", "nes")
        assert result is None


class TestRemoteSourceGetRomByFileName:
    """LaunchBox's Files.xml maps dump filenames onto titles."""

    @pytest.fixture
    def source(self) -> RemoteSource:
        return RemoteSource()

    async def test_file_name_resolves_to_title(self, source: RemoteSource):
        game_entry = {"DatabaseID": "999", "Name": "1943: The Battle of Midway"}

        def side_effect(table, key):
            if table == LAUNCHBOX_FILES_TABLE and key == "1943_v1.3:Commodore Amiga":
                return {"GameName": "1943: The Battle of Midway"}
            if (
                table == LAUNCHBOX_NAME_TABLE
                and key == "1943: The Battle of Midway:Commodore Amiga"
            ):
                return "999"
            if table == LAUNCHBOX_METADATA_TABLE:
                return game_entry
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom_by_file_name("1943_v1.3.lha", "amiga")

        assert result is not None
        assert result.get("DatabaseID", None) == "999"

    async def test_unknown_platform_returns_none(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE, "get", return_value=None
        ) as mock_get:
            result = await source.get_rom_by_file_name("game.zip", "unknown-xyz")

        assert result is None
        mock_get.assert_not_called()

    async def test_no_file_entry_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.get_rom_by_file_name("game.zip", "nes")
        assert result is None

    async def test_file_entry_without_game_name_returns_none(
        self, source: RemoteSource
    ):
        def side_effect(table, _key):
            if table == LAUNCHBOX_FILES_TABLE:
                return {"FileName": "game"}
            return None

        with patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=side_effect):
            result = await source.get_rom_by_file_name("game.zip", "nes")
        assert result is None


class TestRemoteSourceGetMameEntry:
    @pytest.fixture
    def source(self) -> RemoteSource:
        return RemoteSource()

    async def test_cache_miss_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.get_mame_entry("pacman.zip")
        assert result is None

    async def test_cache_hit_returns_dict(self, source: RemoteSource):
        # Real LaunchBox Mame.xml indexes by stem (e.g. `wrlok_l3`, no ext)
        # and carries `<Name>` as the full title.
        mame_entry = {
            "FileName": "wrlok_l3",
            "Name": "Warlok",
            "Year": "1982",
        }
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=mame_entry,
        ) as mock_get:
            result = await source.get_mame_entry("wrlok_l3")
        mock_get.assert_called_once_with(LAUNCHBOX_MAME_TABLE, "wrlok_l3")
        assert result == mame_entry

    async def test_falls_back_to_stem_when_given_filename_with_ext(
        self, source: RemoteSource
    ):
        mame_entry = {"FileName": "wrlok_l3", "Name": "Warlok"}

        def fake_hget(_table, key):
            return mame_entry if key == "wrlok_l3" else None

        with patch.object(
            LAUNCHBOX_METADATA_STORE, "get", side_effect=fake_hget
        ) as mock_get:
            result = await source.get_mame_entry("wrlok_l3.zip")
        # First lookup by raw filename (miss), then by stem (hit).
        assert mock_get.call_count == 2
        assert mock_get.call_args_list[0].args == (LAUNCHBOX_MAME_TABLE, "wrlok_l3.zip")
        assert mock_get.call_args_list[1].args == (LAUNCHBOX_MAME_TABLE, "wrlok_l3")
        assert result == mame_entry

    async def test_empty_input_returns_none(self, source: RemoteSource):
        result = await source.get_mame_entry("")
        assert result is None

    async def test_whitespace_stripped(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE, "get", return_value=None
        ) as mock_get:
            await source.get_mame_entry("  wrlok_l3  ")
        # First call uses the trimmed filename.
        assert mock_get.call_args_list[0].args == (LAUNCHBOX_MAME_TABLE, "wrlok_l3")


class TestRemoteSourceFetchImages:
    @pytest.fixture
    def source(self) -> RemoteSource:
        return RemoteSource()

    async def test_remote_disabled_returns_none(self, source: RemoteSource):
        result = await source.fetch_images(remote_enabled=False)
        assert result is None

    async def test_no_id_returns_none(self, source: RemoteSource):
        result = await source.fetch_images(remote=None, database_id=None)
        assert result is None

    async def test_id_from_database_id_arg(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=REMOTE_IMAGES,
        ) as mock_get:
            result = await source.fetch_images(database_id=1234)
        mock_get.assert_called_once_with(LAUNCHBOX_IMAGE_TABLE, "1234")
        assert result == REMOTE_IMAGES

    async def test_id_from_remote_dict(self, source: RemoteSource):
        with patch.object(
            LAUNCHBOX_METADATA_STORE,
            "get",
            return_value=REMOTE_IMAGES,
        ) as mock_get:
            result = await source.fetch_images(remote={"DatabaseID": "1234"})
        mock_get.assert_called_once_with(LAUNCHBOX_IMAGE_TABLE, "1234")
        assert result == REMOTE_IMAGES

    async def test_cache_miss_returns_none(self, source: RemoteSource):
        with patch.object(LAUNCHBOX_METADATA_STORE, "get", return_value=None):
            result = await source.fetch_images(database_id=9999)
        assert result is None


# ===========================================================================
# TestBuildLaunchboxMetadata
# ===========================================================================


class TestBuildLaunchboxMetadata:
    def test_local_only(self):
        local = {
            "ReleaseDate": "1985-09-13",
            "MaxPlayers": "2",
            "Genre": "Platformer",
            "Publisher": "Nintendo",
            "Developer": "Nintendo",
            "PlayMode": "Single Player",
            "CommunityStarRating": "4.0",
            "CommunityStarRatingTotalVotes": "500",
        }
        meta = build_launchbox_metadata(local=local, remote=None, images=[])
        assert meta.get("max_players", None) == 2
        assert meta.get("genres", []) == ["Platformer"]
        assert "Nintendo" in meta.get("companies", [])
        assert meta.get("cooperative", None) is False

    def test_remote_only(self):
        meta = build_launchbox_metadata(local=None, remote=REMOTE_ENTRY, images=[])
        assert meta.get("max_players", None) == 2
        assert meta.get("genres", []) == ["Platformer"]
        assert meta.get("community_rating", None) == 4.5
        assert meta.get("community_rating_count", None) == 1000

    def test_local_takes_precedence_over_remote(self):
        local = {"MaxPlayers": "4", "Genre": "RPG"}
        remote = {"MaxPlayers": "1", "Genres": "Platformer"}
        meta = build_launchbox_metadata(local=local, remote=remote, images=[])
        assert meta.get("max_players", None) == 4
        assert meta.get("genres", []) == ["RPG"]

    def test_release_date_parsed(self):
        local = {"ReleaseDate": "1985-09-13T00:00:00"}
        meta = build_launchbox_metadata(local=local, remote=None, images=[])
        assert isinstance(meta["first_release_date"], int)
        assert meta["first_release_date"] > 0

    def test_esrb_stripped(self):
        remote = {**REMOTE_ENTRY, "ESRB": "E - Everyone"}
        meta = build_launchbox_metadata(local=None, remote=remote, images=[])
        assert meta.get("esrb", None) == "E"

    def test_cooperative_from_playmode(self):
        local = {"PlayMode": "Cooperative"}
        meta = build_launchbox_metadata(local=local, remote=None, images=[])
        assert meta.get("cooperative", None) is True

    def test_youtube_video_id_extracted(self):
        local = {"VideoUrl": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}
        meta = build_launchbox_metadata(local=local, remote=None, images=[])
        assert meta.get("youtube_video_id", None) == "dQw4w9WgXcQ"

    def test_companies_deduplicated(self):
        local = {"Developer": "Nintendo", "Publisher": "Nintendo"}
        meta = build_launchbox_metadata(local=local, remote=None, images=[])
        assert meta.get("companies", []) == ["Nintendo"]

    def test_images_passed_through(self):
        images = [
            LaunchboxImage(
                url="https://images.launchbox-app.com/cover.png", type="Box - Front"
            )
        ]
        meta = build_launchbox_metadata(local=None, remote=None, images=images)
        assert meta.get("images", []) == images


class TestGetVideo:
    @pytest.fixture
    def videos_dir(self, tmp_path: Path, monkeypatch) -> Path:
        videos_root = tmp_path / "Videos"
        videos_root.mkdir()
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.media.LAUNCHBOX_VIDEOS_DIR",
            videos_root,
        )
        # file_uri_for_local_path is rooted at LAUNCHBOX_LOCAL_DIR: patch so our
        # tmp videos sit under it and produce a well-formed URL.
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.utils.LAUNCHBOX_LOCAL_DIR",
            tmp_path,
        )
        return videos_root

    def _req(
        self, fs_name: str, title: str = "", platform: str = "NES"
    ) -> MediaRequest:
        return MediaRequest(
            platform_name=platform,
            fs_name=fs_name,
            title=title,
            region_hint=None,
            remote_images=None,
            remote_enabled=False,
        )

    def test_no_platform_returns_none(self, videos_dir: Path):
        req = MediaRequest(
            platform_name=None,
            fs_name="game.nes",
            title="",
            region_hint=None,
            remote_images=None,
            remote_enabled=False,
        )
        assert _get_video(req) is None

    def test_missing_platform_dir_returns_none(self, videos_dir: Path):
        # videos_dir has no "NES" subdirectory
        assert _get_video(self._req("mario.nes")) is None

    def test_finds_mp4_by_fs_stem(self, videos_dir: Path):
        platform_dir = videos_dir / "NES"
        platform_dir.mkdir()
        (platform_dir / "Mario.mp4").write_bytes(b"")

        url = _get_video(self._req("Mario.nes"))
        assert url == "launchbox-file://Videos/NES/Mario.mp4"

    def test_falls_back_to_title_stem(self, videos_dir: Path):
        platform_dir = videos_dir / "NES"
        platform_dir.mkdir()
        (platform_dir / "Super Mario Bros.webm").write_bytes(b"")

        url = _get_video(self._req("roms-mario-1.nes", title="Super Mario Bros"))
        assert url == "launchbox-file://Videos/NES/Super Mario Bros.webm"

    def test_multiple_extensions_tried(self, videos_dir: Path):
        platform_dir = videos_dir / "NES"
        platform_dir.mkdir()
        (platform_dir / "Mario.mkv").write_bytes(b"")

        url = _get_video(self._req("Mario.nes"))
        assert url is not None
        assert url.endswith(".mkv")

    def test_no_match_returns_none(self, videos_dir: Path):
        platform_dir = videos_dir / "NES"
        platform_dir.mkdir()
        (platform_dir / "Zelda.mp4").write_bytes(b"")

        assert _get_video(self._req("Mario.nes")) is None


class TestPopulateRomSpecificPaths:
    def _rom(self) -> MagicMock:
        rom = MagicMock()
        rom.platform_id = 7
        rom.id = 42
        return rom

    def test_no_video_url_is_noop(self):
        metadata: LaunchboxMetadata = {"first_release_date": None, "images": []}
        with patch(
            "handler.metadata.launchbox_handler.media.get_preferred_media_types"
        ) as mock_preferred:
            from config.config_manager import MetadataMediaType

            mock_preferred.return_value = [MetadataMediaType.VIDEO]
            populate_rom_specific_paths(metadata, self._rom())
        assert "video_path" not in metadata

    def test_video_url_populates_path(self):
        metadata: LaunchboxMetadata = {
            "first_release_date": None,
            "images": [],
            "video_url": "launchbox-file://Videos/NES/Mario.mp4",
        }
        with patch(
            "handler.metadata.launchbox_handler.media.get_preferred_media_types"
        ) as mock_preferred:
            from config.config_manager import MetadataMediaType

            mock_preferred.return_value = [MetadataMediaType.VIDEO]
            populate_rom_specific_paths(metadata, self._rom())
        path = metadata.get("video_path") or ""
        assert path.endswith("/video.mp4")
        assert "7" in path and "42" in path

    def test_video_path_preserves_source_extension(self):
        from config.config_manager import MetadataMediaType

        for src_ext, expected in (
            (".mkv", "/video.mkv"),
            (".webm", "/video.webm"),
            (".MOV", "/video.mov"),
        ):
            metadata: LaunchboxMetadata = {
                "first_release_date": None,
                "images": [],
                "video_url": f"launchbox-file://Videos/NES/Mario{src_ext}",
            }
            with patch(
                "handler.metadata.launchbox_handler.media.get_preferred_media_types"
            ) as mock_preferred:
                mock_preferred.return_value = [MetadataMediaType.VIDEO]
                populate_rom_specific_paths(metadata, self._rom())
            assert (metadata.get("video_path") or "").endswith(expected)

    def test_video_not_in_preferred_media_skips(self):
        metadata: LaunchboxMetadata = {
            "first_release_date": None,
            "images": [],
            "video_url": "launchbox-file://Videos/NES/Mario.mp4",
        }
        with patch(
            "handler.metadata.launchbox_handler.media.get_preferred_media_types"
        ) as mock_preferred:
            mock_preferred.return_value = []
            populate_rom_specific_paths(metadata, self._rom())
        assert "video_path" not in metadata

    def test_box_art_urls_populate_paths(self):
        from config.config_manager import MetadataMediaType

        metadata: LaunchboxMetadata = {
            "first_release_date": None,
            "images": [],
            "box2d_back_url": "https://images.launchbox-app.com/back.png",
            "box2d_side_url": "launchbox-file://Images/NES/Box - Spine/Mario-01.png",
            "box3d_url": "https://images.launchbox-app.com/3d.png",
        }
        with patch(
            "handler.metadata.launchbox_handler.media.get_preferred_media_types"
        ) as mock_preferred:
            mock_preferred.return_value = [
                MetadataMediaType.BOX2D,
                MetadataMediaType.BOX2D_BACK,
                MetadataMediaType.BOX2D_SIDE,
            ]
            populate_rom_specific_paths(metadata, self._rom())

        # The same paths ScreenScraper stores each face at.
        assert metadata.get("box2d_back_path") == (
            "roms/7/42/box2d_back/box2d_back.png"
        )
        assert metadata.get("box2d_side_path") == (
            "roms/7/42/box2d_side/box2d_side.png"
        )
        # No URL for the front, and the 3D box isn't a preferred media type.
        assert "box2d_path" not in metadata
        assert "box3d_path" not in metadata


class TestBoxArt:
    def _image(self, file_name: str, type_: str, region: str = "") -> dict[str, Any]:
        return {"FileName": file_name, "Type": type_, "Region": region}

    def _req(
        self,
        images: list[dict[str, Any]],
        shortcodes: tuple[str, ...] = (),
        *,
        platform_name: str | None = None,
        fs_name: str = "",
    ) -> MediaRequest:
        return MediaRequest(
            platform_name=platform_name,
            fs_name=fs_name,
            title="",
            region_hint=None,
            remote_images=images,
            remote_enabled=True,
            region_shortcodes=shortcodes,
        )

    def test_remote_faces_follow_rom_region(self):
        images = [
            self._image("front-eu.png", "Box - Front", "Europe"),
            self._image("front-us.png", "Box - Front", "North America"),
            self._image("back-eu.png", "Box - Back", "Europe"),
            self._image("back-us.png", "Box - Back", "North America"),
            self._image("spine.png", "Box - Spine"),
            self._image("3d.png", "Box - 3D"),
            self._image("screen.png", "Screenshot - Gameplay"),
        ]
        rom = build_rom(
            local=None,
            remote=REMOTE_ENTRY,
            launchbox_id=1,
            media_req=self._req(images, ("us", "eu")),
        )
        metadata = rom.get("launchbox_metadata")
        assert metadata is not None
        base = "https://images.launchbox-app.com"
        assert metadata.get("box2d_url") == f"{base}/front-us.png"
        assert metadata.get("box2d_back_url") == f"{base}/back-us.png"
        assert metadata.get("box2d_side_url") == f"{base}/spine.png"
        assert metadata.get("box3d_url") == f"{base}/3d.png"

    def test_faces_follow_the_front_region(self):
        images = [
            self._image("front-eu.png", "Box - Front", "Europe"),
            self._image("back-us.png", "Box - Back", "North America"),
            self._image("back-eu.png", "Box - Back", "Europe"),
            self._image("spine-us.png", "Box - Spine", "North America"),
        ]
        # A "(USA)" ROM whose only front is European gets the European back,
        # and the spine falls back to the US one the ROM prefers.
        urls = {
            art.url_key: url
            for art, url in _get_box_art(self._req(images, ("us",))).items()
        }
        base = "https://images.launchbox-app.com"
        assert urls == {
            "box2d_url": f"{base}/front-eu.png",
            "box2d_back_url": f"{base}/back-eu.png",
            "box2d_side_url": f"{base}/spine-us.png",
        }

    def test_faces_follow_a_local_front_region(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        lb_root = tmp_path / "launchbox"
        platform_root = lb_root / "Images" / "NES"
        for category, region in (
            ("Box - Front", "North America"),
            ("Box - Back", "Europe"),
            ("Box - Back", "North America"),
        ):
            folder = platform_root / category / region
            folder.mkdir(parents=True)
            (folder / "Mario-01.png").write_bytes(b"")
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.media.LAUNCHBOX_IMAGES_DIR",
            lb_root / "Images",
        )
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.utils.LAUNCHBOX_LOCAL_DIR",
            lb_root,
        )

        req = self._req(
            [
                self._image("spine-eu.png", "Box - Spine", "Europe"),
                self._image("spine-us.png", "Box - Spine", "North America"),
            ],
            ("eu",),
            platform_name="NES",
            fs_name="Mario.nes",
        )
        urls = {art.url_key: url for art, url in _get_box_art(req).items()}
        assert urls == {
            "box2d_url": (
                "launchbox-file://Images/NES/Box - Front/North America/Mario-01.png"
            ),
            "box2d_back_url": (
                "launchbox-file://Images/NES/Box - Back/North America/Mario-01.png"
            ),
            "box2d_side_url": "https://images.launchbox-app.com/spine-us.png",
        }

    def test_reconstructed_back_is_a_fallback(self):
        images = [self._image("back-rec.png", "Box - Back - Reconstructed")]
        urls = {
            art.url_key: url for art, url in _get_box_art(self._req(images)).items()
        }
        assert urls == {
            "box2d_back_url": "https://images.launchbox-app.com/back-rec.png"
        }

    def test_remote_disabled_yields_nothing(self):
        req = MediaRequest(
            platform_name=None,
            fs_name="",
            title="",
            region_hint=None,
            remote_images=[self._image("back.png", "Box - Back")],
            remote_enabled=False,
        )
        assert _get_box_art(req) == {}

    def test_local_image_overrides_remote(self, tmp_path: Path, monkeypatch) -> None:
        lb_root = tmp_path / "launchbox"
        images_root = lb_root / "Images"
        back_dir = images_root / "NES" / "Box - Back" / "North America"
        back_dir.mkdir(parents=True)
        (back_dir / "Mario-01.png").write_bytes(b"")
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.media.LAUNCHBOX_IMAGES_DIR",
            images_root,
        )
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.utils.LAUNCHBOX_LOCAL_DIR",
            lb_root,
        )

        req = self._req(
            [
                self._image("back.png", "Box - Back"),
                self._image("3d.png", "Box - 3D"),
            ],
            platform_name="NES",
            fs_name="Mario.nes",
        )
        urls = {art.url_key: url for art, url in _get_box_art(req).items()}
        assert urls == {
            "box2d_back_url": (
                "launchbox-file://Images/NES/Box - Back/North America/Mario-01.png"
            ),
            "box3d_url": "https://images.launchbox-app.com/3d.png",
        }


class TestRemoteMediaReq:
    def test_explicit_platform_name_wins(self):
        req = remote_media_req(
            remote={"Name": "Super Mario Bros.", "Platform": "Wii"},
            remote_images=None,
            remote_enabled=True,
            platform_name="Nintendo Entertainment System",
            fs_name="mario.nes",
        )
        assert req.platform_name == "Nintendo Entertainment System"
        assert req.fs_name == "mario.nes"
        assert req.title == "Super Mario Bros."

    def test_falls_back_to_remote_platform(self):
        req = remote_media_req(
            remote={"Name": "H.E.R.O.", "Platform": "Atari 2600"},
            remote_images=None,
            remote_enabled=True,
        )
        assert req.platform_name == "Atari 2600"
        assert req.fs_name == ""
        assert req.title == "H.E.R.O."

    def test_no_platform_available_is_none(self):
        req = remote_media_req(
            remote={"Name": "Some Game"},
            remote_images=None,
            remote_enabled=True,
        )
        assert req.platform_name is None


class TestRegionAwareCover:
    """Regression tests for #3706: remote cover art should match the ROM region."""

    def _image(
        self, file_name: str, region: str, type_: str = "Box - Front"
    ) -> dict[str, Any]:
        return {"FileName": file_name, "Type": type_, "Region": region}

    def _req(
        self, images: list[dict[str, Any]], shortcodes: tuple[str, ...]
    ) -> MediaRequest:
        return MediaRequest(
            platform_name=None,
            fs_name="",
            title="",
            region_hint=None,
            remote_images=images,
            remote_enabled=True,
            region_shortcodes=shortcodes,
        )

    def test_launchbox_region_to_shortcode(self):
        assert launchbox_region_to_shortcode("North America") == "us"
        assert launchbox_region_to_shortcode("Europe") == "eu"
        assert launchbox_region_to_shortcode("Japan") == "jp"
        assert launchbox_region_to_shortcode("World") == "wor"
        assert launchbox_region_to_shortcode("United Kingdom") == "uk"
        assert launchbox_region_to_shortcode("") is None
        assert launchbox_region_to_shortcode(None) is None

    def test_select_prefers_region_match_within_type(self):
        images = [
            self._image("eu.png", "Europe"),
            self._image("us.png", "North America"),
        ]
        # USA rom must pick the North America box, not the first (EU) one.
        best = _select_remote_cover(images, ("us", "eu"))
        assert best is not None and best["FileName"] == "us.png"

    def test_select_falls_back_to_first_without_region_info(self):
        images = [
            self._image("first.png", ""),
            self._image("second.png", ""),
        ]
        # With preferred regions present but no usable Region data on images,
        # selection should fall back to the first image (preserves prior behavior).
        best = _select_remote_cover(images, ("us",))
        assert best is not None and best["FileName"] == "first.png"

    def test_select_type_priority_beats_region(self):
        images = [
            self._image("us-3d.png", "North America", type_="Box - 3D"),
            self._image("eu-front.png", "Europe", type_="Box - Front"),
        ]
        # A same-region "Box - 3D" must not win over a higher-priority "Box - Front".
        best = _select_remote_cover(images, ("us", "eu"))
        assert best is not None and best["FileName"] == "eu-front.png"

    def test_get_cover_uses_region_shortcodes(self):
        # The 007: Nightfire (USA) scenario: two Box - Front covers, EU listed first.
        images = [
            self._image("nightfire-eu.png", "Europe"),
            self._image("nightfire-us.png", "North America"),
        ]
        cover = _get_cover(self._req(images, ("us", "wor", "eu")))
        assert cover == "https://images.launchbox-app.com/nightfire-us.png"

    def test_rom_region_shortcodes_from_filename(self):
        codes = rom_region_shortcodes("007 - Nightfire (USA).chd")
        assert codes[0] == "us"

    def test_rom_region_shortcodes_follow_prefer_config(self):
        config = MagicMock(
            SCAN_REGION_PRIORITY=["eu", "us"], SCAN_REGION_MODE="prefer_config"
        )
        with patch(
            "handler.metadata.launchbox_handler.media.cm.get_config",
            return_value=config,
        ):
            assert rom_region_shortcodes("007 - Nightfire (USA).chd") == ("eu", "us")
            assert rom_region_shortcodes("007 - Nightfire.chd") == ("eu", "us")

    def test_untagged_rom_has_no_region_shortcodes_under_prefer_rom_tags(self):
        config = MagicMock(
            SCAN_REGION_PRIORITY=["eu", "us"], SCAN_REGION_MODE="prefer_rom_tags"
        )
        with patch(
            "handler.metadata.launchbox_handler.media.cm.get_config",
            return_value=config,
        ):
            assert rom_region_shortcodes("007 - Nightfire.chd") == ()


class TestRemoteMatchLocalImages:
    """Regression test for bug where remote-matched roms skipped local image lookup.

    When a ROM matches only via the remote Metadata.xml (no local XML entry),
    the handler previously passed platform_name=None to remote_media_req, which
    caused _build_local_media_context to bail and never search on-disk images.
    """

    async def test_remote_match_finds_local_images(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Arrange: images on disk, no local XML match, remote returns a hit.
        # Use "Clear Logo" + "Box - Front" to exercise both _get_images and
        # _get_cover through the same remote-match path.
        lb_root = tmp_path / "launchbox"
        images_root = lb_root / "Images"
        logo_dir = images_root / "Atari 2600" / "Clear Logo"
        box_dir = images_root / "Atari 2600" / "Box - Front"
        logo_dir.mkdir(parents=True)
        box_dir.mkdir(parents=True)
        (logo_dir / "H.E.R.O-01.png").write_bytes(b"")
        (box_dir / "H.E.R.O-01.png").write_bytes(b"")

        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.media.LAUNCHBOX_IMAGES_DIR",
            images_root,
        )
        monkeypatch.setattr(
            "handler.metadata.launchbox_handler.utils.LAUNCHBOX_LOCAL_DIR",
            lb_root,
        )

        h = LaunchboxHandler()
        h._local = MagicMock(spec=LocalSource)
        h._remote = MagicMock(spec=RemoteSource)
        h._local.get_rom = AsyncMock(return_value=None)
        h._remote.get_mame_entry = AsyncMock(return_value=None)
        h._remote.get_rom_by_file_name = AsyncMock(return_value=None)
        h._remote.get_rom = AsyncMock(
            return_value={
                "DatabaseID": "42",
                "Name": "H.E.R.O.",
                "Platform": "Atari 2600",
            }
        )
        h._remote.fetch_images = AsyncMock(return_value=None)
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: True)
        monkeypatch.setattr(LAUNCHBOX_METADATA_STORE, "exists", lambda: True)

        with patch(
            "handler.metadata.launchbox_handler.handler.fs_rom_handler"
        ) as mock_fs:
            mock_fs.get_file_name_with_no_tags.return_value = "hero"
            result = await h.get_rom("hero.a26", "atari2600")

        # Assert: both the clear logo and box-front cover resolved to
        # launchbox-file:// URLs, even though the local XML never matched.
        assert "launchbox_metadata" in result
        images = result["launchbox_metadata"]["images"]
        assert len(images) == 1
        assert "type" in images[0]
        assert "url" in images[0]
        assert images[0]["type"] == "Clear Logo"
        assert images[0]["url"] == (
            "launchbox-file://Images/Atari 2600/Clear Logo/H.E.R.O-01.png"
        )
        assert "url_cover" in result
        assert result["url_cover"] == (
            "launchbox-file://Images/Atari 2600/Box - Front/H.E.R.O-01.png"
        )


class TestBuildRom:
    def test_name_from_local_title(self):
        local = {"Title": "Super Mario Bros.", "Notes": "Classic platformer"}
        rom = build_rom(local=local, remote=None, launchbox_id=1234)
        assert rom.get("name", None) == "Super Mario Bros."
        assert rom.get("summary", None) == "Classic platformer"
        assert rom.get("launchbox_id", None) == 1234

    def test_name_falls_back_to_remote(self):
        rom = build_rom(local=None, remote=REMOTE_ENTRY, launchbox_id=1234)
        assert rom.get("name", None) == "Super Mario Bros."
        assert rom.get("summary", None) == "Jump and run platformer by Nintendo."

    def test_local_name_overrides_remote(self):
        local = {"Title": "Local Title", "Notes": "Local Notes"}
        rom = build_rom(local=local, remote=REMOTE_ENTRY, launchbox_id=1234)
        assert rom.get("name", None) == "Local Title"
        assert rom.get("summary", None) == "Local Notes"

    def test_no_media_req_yields_empty_media(self):
        rom = build_rom(
            local=None, remote=REMOTE_ENTRY, launchbox_id=1234, media_req=None
        )
        assert rom.get("url_cover", None) == ""
        assert rom.get("url_screenshots", None) == []
        assert rom.get("url_manual", None) == ""

    def test_launchbox_id_set(self):
        rom = build_rom(local=None, remote=REMOTE_ENTRY, launchbox_id=42)
        assert rom.get("launchbox_id", None) == 42


# ===========================================================================
# TestLaunchboxHandler
# ===========================================================================


class TestLaunchboxHandlerEnabled:
    def test_is_cloud_enabled_true(self):
        with patch(
            "handler.metadata.launchbox_handler.handler.LAUNCHBOX_API_ENABLED", True
        ):
            assert LaunchboxHandler.is_cloud_enabled() is True

    def test_is_cloud_enabled_false(self):
        with patch(
            "handler.metadata.launchbox_handler.handler.LAUNCHBOX_API_ENABLED", False
        ):
            assert LaunchboxHandler.is_cloud_enabled() is False

    def test_is_local_enabled_true(self, tmp_path: Path):
        platforms = tmp_path / "Data" / "Platforms"
        platforms.mkdir(parents=True)
        with patch(
            "handler.metadata.launchbox_handler.handler.LAUNCHBOX_PLATFORMS_DIR",
            platforms,
        ):
            assert LaunchboxHandler.is_local_enabled() is True

    def test_is_local_enabled_false(self):
        with patch(
            "handler.metadata.launchbox_handler.handler.LAUNCHBOX_PLATFORMS_DIR",
            Path("/does/not/exist"),
        ):
            assert LaunchboxHandler.is_local_enabled() is False

    def test_is_enabled_true_when_cloud(self):
        with patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=True):
            with patch.object(LaunchboxHandler, "is_local_enabled", return_value=False):
                assert LaunchboxHandler.is_enabled() is True

    def test_is_enabled_true_when_local(self):
        with patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=False):
            with patch.object(LaunchboxHandler, "is_local_enabled", return_value=True):
                assert LaunchboxHandler.is_enabled() is True

    def test_is_enabled_false_when_both_off(self):
        with patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=False):
            with patch.object(LaunchboxHandler, "is_local_enabled", return_value=False):
                assert LaunchboxHandler.is_enabled() is False


class TestLaunchboxHandlerHeartbeat:
    async def test_unhealthy_when_cloud_store_is_missing(self):
        handler = LaunchboxHandler()
        with (
            patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=True),
            patch.object(LaunchboxHandler, "is_local_enabled", return_value=False),
        ):
            assert await handler.heartbeat() is False

    async def test_healthy_when_cloud_store_is_built(self):
        handler = LaunchboxHandler()
        with LAUNCHBOX_METADATA_STORE.build() as writer:
            writer.put(LAUNCHBOX_METADATA_TABLE, "1", {"Name": "Game"})

        with (
            patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=True),
            patch.object(LaunchboxHandler, "is_local_enabled", return_value=False),
        ):
            assert await handler.heartbeat() is True

    async def test_unhealthy_while_the_first_import_is_still_running(self):
        handler = LaunchboxHandler()
        with (
            patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=True),
            patch.object(LaunchboxHandler, "is_local_enabled", return_value=False),
            LAUNCHBOX_METADATA_STORE.build() as writer,
        ):
            writer.put(LAUNCHBOX_METADATA_TABLE, "1", {"Name": "Game"})
            writer.flush()
            assert await handler.heartbeat() is False

    async def test_healthy_from_local_install_without_cloud_store(self):
        handler = LaunchboxHandler()
        with (
            patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=False),
            patch.object(LaunchboxHandler, "is_local_enabled", return_value=True),
        ):
            assert await handler.heartbeat() is True


class TestLaunchboxHandlerGetPlatform:
    def test_delegates_to_get_platform(self):
        handler = LaunchboxHandler()
        p = handler.get_platform("nes")
        assert p.get("launchbox_id", None) == 27

    def test_unknown_platform(self):
        handler = LaunchboxHandler()
        p = handler.get_platform("totally-unknown")
        assert p["launchbox_id"] is None


class TestLaunchboxHandlerGetRom:
    @pytest.fixture
    def handler(self, monkeypatch) -> LaunchboxHandler:
        h = LaunchboxHandler()
        h._local = MagicMock(spec=LocalSource)
        h._remote = MagicMock(spec=RemoteSource)
        h._local.get_rom = AsyncMock(return_value=None)
        h._remote.get_rom = AsyncMock(return_value=None)
        h._remote.get_by_id = AsyncMock(return_value=None)
        h._remote.get_mame_entry = AsyncMock(return_value=None)
        h._remote.get_rom_by_file_name = AsyncMock(return_value=None)
        h._remote.fetch_images = AsyncMock(return_value=None)
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: True)
        monkeypatch.setattr(LAUNCHBOX_METADATA_STORE, "exists", lambda: True)
        return h

    async def test_disabled_returns_fallback(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: False)
        result = await handler.get_rom("game.nes", "nes")
        assert result["launchbox_id"] is None

    async def test_local_found_remote_unavailable(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        local_data = {"Title": "Mario", "DatabaseID": "1234"}
        monkeypatch.setattr(LAUNCHBOX_METADATA_STORE, "exists", lambda: False)
        with patch.object(
            handler._local, "get_rom", new=AsyncMock(return_value=local_data)
        ):
            result = await handler.get_rom("game.nes", "nes")

        assert result.get("launchbox_id", None) == 1234
        assert result.get("name", None) == "Mario"

    async def test_local_found_supplements_remote_by_id(
        self, handler: LaunchboxHandler
    ):
        local_data = {"Title": "Mario", "DatabaseID": "1234"}
        mock_get_by_id = AsyncMock(return_value=REMOTE_ENTRY)
        with (
            patch.object(
                handler._local, "get_rom", new=AsyncMock(return_value=local_data)
            ),
            patch.object(handler._remote, "get_by_id", new=mock_get_by_id),
        ):
            result = await handler.get_rom("game.nes", "nes")

        mock_get_by_id.assert_called_once_with(1234)
        assert result.get("launchbox_id", None) == 1234

    async def test_local_found_supplements_remote_by_title_fallback(
        self, handler: LaunchboxHandler
    ):
        local_data = {"Title": "Mario"}  # no DatabaseID
        mock_get_rom = AsyncMock(return_value=REMOTE_ENTRY)
        with (
            patch.object(
                handler._local, "get_rom", new=AsyncMock(return_value=local_data)
            ),
            patch.object(handler._remote, "get_rom", new=mock_get_rom),
        ):
            result = await handler.get_rom("game.nes", "nes")

        mock_get_rom.assert_called_once_with("Mario", "nes")
        assert result.get("name", None) == "Mario"

    async def test_no_local_no_remote_returns_fallback(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        monkeypatch.setattr(LAUNCHBOX_METADATA_STORE, "exists", lambda: False)
        result = await handler.get_rom("game.nes", "nes")
        assert result["launchbox_id"] is None

    @pytest.mark.parametrize(
        ("cloud_id", "expected_name"),
        [("1234", "Super Mario Bros."), ("28407", "Sorcery+"), (None, "Sorcery+")],
    )
    async def test_loose_local_match_gives_way_to_another_cloud_game(
        self,
        handler: LaunchboxHandler,
        cloud_id: str | None,
        expected_name: str,
    ):
        local = {"Title": "Sorcery+", "DatabaseID": "28407"}
        cloud = {**REMOTE_ENTRY, "DatabaseID": cloud_id} if cloud_id else None

        async def get_local(_fs_name, _slug, *, loose=True):
            return local if loose else None

        with (
            patch.object(handler._local, "get_rom", new=get_local),
            patch.object(handler._remote, "get_rom", new=AsyncMock(return_value=cloud)),
            patch.object(
                handler._remote,
                "get_by_id",
                new=AsyncMock(return_value={**REMOTE_ENTRY, "DatabaseID": "28407"}),
            ),
        ):
            result = await handler.get_rom("Sorcery.dsk", "acpc")

        assert result.get("name") == expected_name

    async def test_tag_in_filename_wins_over_loose_local_match(
        self, handler: LaunchboxHandler
    ):
        async def get_local(_fs_name, _slug, *, loose=True):
            return {"Title": "Sorcery+", "DatabaseID": "28407"} if loose else None

        with (
            patch.object(handler._local, "get_rom", new=get_local),
            patch.object(
                handler._remote, "get_by_id", new=AsyncMock(return_value=REMOTE_ENTRY)
            ),
        ):
            result = await handler.get_rom("Sorcery (launchbox-1234).dsk", "acpc")

        assert result.get("launchbox_id") == 1234

    async def test_tag_in_filename_matches_by_id(self, handler: LaunchboxHandler):
        with patch.object(
            handler._remote, "get_by_id", new=AsyncMock(return_value=REMOTE_ENTRY)
        ):
            result = await handler.get_rom(
                "Super Mario Bros (launchbox-1234).nes", "nes"
            )

        assert result.get("launchbox_id", None) == 1234

    async def test_tag_in_filename_not_found_falls_through_to_name_search(
        self, handler: LaunchboxHandler
    ):
        with (
            patch.object(
                handler._remote,
                "get_rom",
                new=AsyncMock(return_value=REMOTE_ENTRY),
            ),
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            # fs_rom_handler.get_file_name_with_no_tags strips the tag
            mock_fs.get_file_name_with_no_tags.return_value = "Super Mario Bros"
            result = await handler.get_rom(
                "Super Mario Bros (launchbox-9999).nes", "nes"
            )

        # Falls through to name search, which succeeds
        assert result.get("launchbox_id", None) == 1234

    async def test_file_name_index_short_circuits_name_search(
        self, handler: LaunchboxHandler
    ):
        """A filename LaunchBox indexes needs no name rewriting at all."""
        mock_get_rom = AsyncMock(return_value=None)
        with (
            patch.object(
                handler._remote,
                "get_rom_by_file_name",
                new=AsyncMock(return_value=REMOTE_ENTRY),
            ),
            patch.object(handler._remote, "get_rom", new=mock_get_rom),
        ):
            result = await handler.get_rom("Super Mario Bros (USA).zip", "nes")

        assert result.get("launchbox_id", None) == 1234
        mock_get_rom.assert_not_called()

    async def test_name_search_succeeds(self, handler: LaunchboxHandler):
        with (
            patch.object(
                handler._remote,
                "get_rom",
                new=AsyncMock(return_value=REMOTE_ENTRY),
            ),
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = "Super Mario Bros."
            result = await handler.get_rom("Super Mario Bros.nes", "nes")

        assert result.get("launchbox_id", None) == 1234
        assert result.get("name", None) == "Super Mario Bros."

    @pytest.mark.parametrize(
        "no_tags_name",
        (
            "Legend of Zelda, The - A Link to the Past",
            "Legend_of_Zelda,_The_-_A_Link_to_the_Past",
        ),
    )
    async def test_underscore_separator_rewrites_like_spaced_form(
        self, handler: LaunchboxHandler, no_tags_name: str
    ):
        mock_get_rom = AsyncMock(return_value=None)
        with (
            patch.object(handler._remote, "get_rom", new=mock_get_rom),
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = no_tags_name
            await handler.get_rom(f"{no_tags_name}.smc", "snes")

        assert (
            mock_get_rom.call_args.args[0] == "legend of zelda, the: a link to the past"
        )

    async def test_underscore_separated_inverted_article_hits_name_index(
        self, handler: LaunchboxHandler
    ):
        """Both the dash and the article rewrite must fire to reach the key."""
        entry = {
            "DatabaseID": "5678",
            "Name": "The Legend of Zelda: A Link to the Past",
            "Platform": "Super Nintendo Entertainment System",
        }
        index = {
            (
                LAUNCHBOX_NAME_TABLE,
                "the legend of zelda: a link to the past"
                ":Super Nintendo Entertainment System",
            ): "5678",
            (LAUNCHBOX_METADATA_TABLE, "5678"): entry,
        }

        def hget(table, key):
            return index.get((table, key))

        with (
            patch.object(handler._remote, "get_rom", new=RemoteSource().get_rom),
            patch.object(LAUNCHBOX_METADATA_STORE, "get", side_effect=hget),
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = (
                "Legend_of_Zelda,_The_-_A_Link_to_the_Past"
            )
            result = await handler.get_rom(
                "Legend_of_Zelda,_The_-_A_Link_to_the_Past.smc", "snes"
            )

        assert result.get("launchbox_id", None) == 5678

    async def test_name_search_fails_returns_fallback(self, handler: LaunchboxHandler):
        with patch(
            "handler.metadata.launchbox_handler.handler.fs_rom_handler"
        ) as mock_fs:
            mock_fs.get_file_name_with_no_tags.return_value = "Unknown Game"
            result = await handler.get_rom("Unknown Game.nes", "nes")
        assert result["launchbox_id"] is None

    async def test_keep_tags_true_skips_tag_stripping(self, handler: LaunchboxHandler):
        with patch(
            "handler.metadata.launchbox_handler.handler.fs_rom_handler"
        ) as mock_fs:
            await handler.get_rom("Game (USA).nes", "nes", keep_tags=True)
            # fs_rom_handler.get_file_name_with_no_tags should NOT be called
            mock_fs.get_file_name_with_no_tags.assert_not_called()

    @pytest.mark.parametrize("platform_slug", ["arcade", "mame", "naomi"])
    async def test_arcade_mame_resolves_shortname_to_full_title(
        self, handler: LaunchboxHandler, platform_slug: str
    ):
        mame_entry = {"FileName": "wrlok_l3", "Name": "Warlok"}
        remote_entry = {"DatabaseID": "999", "Name": "Warlok"}
        with (
            patch.object(
                handler._remote,
                "get_mame_entry",
                new=AsyncMock(return_value=mame_entry),
            ) as mock_mame,
            patch.object(
                handler._remote,
                "get_rom",
                new=AsyncMock(return_value=remote_entry),
            ) as mock_get_rom,
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = "wrlok_l3"
            result = await handler.get_rom("wrlok_l3.zip", platform_slug)

        mock_mame.assert_called_once_with("wrlok_l3.zip")
        # Search term should be the MAME Name, lowercased.
        assert mock_get_rom.call_args.args[0] == "warlok"
        assert result.get("name", None) == "Warlok"
        assert result.get("launchbox_id", None) == 999

    async def test_arcade_mame_miss_falls_back_to_filename_search(
        self, handler: LaunchboxHandler
    ):
        with (
            patch.object(
                handler._remote,
                "get_mame_entry",
                new=AsyncMock(return_value=None),
            ) as mock_mame,
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = "wrlok_l3"
            result = await handler.get_rom("wrlok_l3.zip", "arcade")

        mock_mame.assert_called_once_with("wrlok_l3.zip")
        assert result["launchbox_id"] is None

    async def test_arcade_mame_only_match_sets_fallback_name(
        self, handler: LaunchboxHandler
    ):
        # MAME entry exists but Metadata.xml has no matching game: still surface
        # the MAME name as the rom name.
        mame_entry = {"FileName": "wrlok_l3", "Name": "Warlok"}
        with (
            patch.object(
                handler._remote,
                "get_mame_entry",
                new=AsyncMock(return_value=mame_entry),
            ),
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = "wrlok_l3"
            result = await handler.get_rom("wrlok_l3.zip", "arcade")

        assert result["launchbox_id"] is None
        assert result.get("name", None) == "Warlok"

    async def test_non_arcade_platform_skips_mame_lookup(
        self, handler: LaunchboxHandler
    ):
        with (
            patch.object(
                handler._remote, "get_mame_entry", new=AsyncMock()
            ) as mock_mame,
            patch(
                "handler.metadata.launchbox_handler.handler.fs_rom_handler"
            ) as mock_fs,
        ):
            mock_fs.get_file_name_with_no_tags.return_value = "wrlok_l3"
            await handler.get_rom("wrlok_l3.zip", "nes")

        mock_mame.assert_not_called()


class TestLaunchboxHandlerGetRomById:
    @pytest.fixture
    def handler(self, monkeypatch) -> LaunchboxHandler:
        h = LaunchboxHandler()
        h._remote = MagicMock(spec=RemoteSource)
        h._remote.get_by_id = AsyncMock(return_value=None)
        h._remote.fetch_images = AsyncMock(return_value=None)
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: True)
        return h

    async def test_disabled_returns_fallback(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: False)
        result = await handler.get_rom_by_id(1234)
        assert result["launchbox_id"] is None

    async def test_remote_disabled_returns_fallback(self, handler: LaunchboxHandler):
        result = await handler.get_rom_by_id(1234, remote_enabled=False)
        assert result["launchbox_id"] is None

    async def test_not_in_cache_returns_fallback(self, handler: LaunchboxHandler):
        result = await handler.get_rom_by_id(9999)
        assert result["launchbox_id"] is None

    async def test_found_returns_launchbox_rom(self, handler: LaunchboxHandler):
        with (
            patch.object(
                handler._remote,
                "get_by_id",
                new=AsyncMock(return_value=REMOTE_ENTRY),
            ),
            patch.object(
                handler._remote,
                "fetch_images",
                new=AsyncMock(return_value=REMOTE_IMAGES),
            ),
        ):
            result = await handler.get_rom_by_id(1234)

        assert result.get("launchbox_id", None) == 1234
        assert result.get("name", None) == "Super Mario Bros."
        assert result.get("launchbox_metadata") is not None


class TestLaunchboxHandlerSearch:
    @pytest.fixture
    def handler(self, monkeypatch) -> LaunchboxHandler:
        h = LaunchboxHandler()
        h._local = MagicMock(spec=LocalSource)
        h._remote = MagicMock(spec=RemoteSource)
        h._local.get_rom = AsyncMock(return_value=None)
        h._remote.get_rom = AsyncMock(return_value=None)
        h._remote.get_by_id = AsyncMock(return_value=None)
        h._remote.get_mame_entry = AsyncMock(return_value=None)
        h._remote.get_rom_by_file_name = AsyncMock(return_value=None)
        h._remote.fetch_images = AsyncMock(return_value=None)
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: True)
        monkeypatch.setattr(LAUNCHBOX_METADATA_STORE, "exists", lambda: True)
        return h

    async def test_get_matched_roms_by_name_disabled_returns_empty(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: False)
        result = await handler.get_matched_roms_by_name("Mario", "nes")
        assert result == []

    async def test_get_matched_roms_by_name_found(self, handler: LaunchboxHandler):
        with patch.object(
            handler._remote, "get_rom", new=AsyncMock(return_value=REMOTE_ENTRY)
        ):
            result = await handler.get_matched_roms_by_name("Super Mario Bros.", "nes")

        assert len(result) == 1
        assert result[0].get("launchbox_id", 0) == 1234

    async def test_get_matched_rom_by_id_disabled_returns_none(
        self, handler: LaunchboxHandler, monkeypatch
    ):
        monkeypatch.setattr(LaunchboxHandler, "is_enabled", lambda *_: False)
        result = await handler.get_matched_rom_by_id(1234)
        assert result is None

    async def test_get_matched_rom_by_id_found(self, handler: LaunchboxHandler):
        with patch.object(
            handler._remote, "get_by_id", new=AsyncMock(return_value=REMOTE_ENTRY)
        ):
            result = await handler.get_matched_rom_by_id(1234)
        assert result is not None
        assert result.get("launchbox_id", None) == 1234

    async def test_get_matched_rom_by_id_not_found_returns_none(
        self, handler: LaunchboxHandler
    ):
        result = await handler.get_matched_rom_by_id(9999)
        assert result is None
