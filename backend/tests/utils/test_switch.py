from pathlib import PurePath

import pytest

from models.rom import RomIdentity, SaveTargetLayout
from utils import switch


class TestIsBaseTitleId:
    @pytest.mark.parametrize(
        "title_id",
        ["0100ABCD12340000", "0100F4700B2E0000", "0100abcd12340000"],
    )
    def test_base_ids_are_recognized(self, title_id: str) -> None:
        assert switch.is_base_title_id(title_id)

    @pytest.mark.parametrize(
        "title_id",
        [
            "0100ABCD12340800",  # update: odd program-index nibble
            "0100ABCD12341001",  # DLC: low bits set
            "",
            "000",
            "0100ABCD1234ZZZ0",  # non-hex nibble
        ],
    )
    def test_non_base_ids_are_rejected(self, title_id: str) -> None:
        assert not switch.is_base_title_id(title_id)


class TestIsExtractedContent:
    @pytest.mark.parametrize(
        "rel_path",
        ["romfs/data/a.bfres", "exefs/main", "ExeFS/main.npdm", "v65536/RomFS/b.arc"],
    )
    def test_files_in_an_extracted_tree(self, rel_path: str) -> None:
        assert switch.is_extracted_content(PurePath(rel_path))

    @pytest.mark.parametrize(
        "rel_path", ["Game.nsp", "updates/Game.nsp", "romfs", "romfs.nsp", "."]
    )
    def test_files_outside_an_extracted_tree(self, rel_path: str) -> None:
        assert not switch.is_extracted_content(PurePath(rel_path))


class TestDeriveBaseTitleId:
    def test_update_resolves_to_its_base(self) -> None:
        assert switch.derive_base_title_id("0100ABCD12340800") == "0100ABCD12340000"

    def test_dlc_resolves_to_its_base(self) -> None:
        assert switch.derive_base_title_id("0100ABCD12341001") == "0100ABCD12340000"

    def test_a_base_id_is_left_alone(self) -> None:
        assert switch.derive_base_title_id("0100ABCD12340000") == "0100ABCD12340000"

    def test_case_of_the_program_index_nibble_is_preserved(self) -> None:
        assert switch.derive_base_title_id("0100abcd1234e000") == "0100abcd1234e000"
        assert switch.derive_base_title_id("0100ABCD1234E000") == "0100ABCD1234E000"

    @pytest.mark.parametrize("title_id", ["", "000", "0100ABCD1234ZZZ0"])
    def test_unparseable_ids_yield_nothing(self, title_id: str) -> None:
        assert switch.derive_base_title_id(title_id) is None


_BASE_FOLDER = RomIdentity(
    title_id="0100ABCD12340000",
    save_target="0100ABCD12340000",
    save_target_layout=SaveTargetLayout.FOLDER_EXACT,
)


class TestNormalizeIdentity:
    @pytest.mark.parametrize(
        "title_id",
        [
            pytest.param("0100ABCD12340800", id="update"),
            pytest.param("0100ABCD12340000", id="base-without-save-target"),
        ],
    )
    def test_switch_ids_key_saves_by_the_base_id(self, title_id: str) -> None:
        identity = RomIdentity(title_id=title_id)

        assert switch.normalize_identity(True, identity) == _BASE_FOLDER

    def test_a_base_id_keeps_its_save_target(self) -> None:
        identity = RomIdentity(
            title_id="0100ABCD12340000",
            save_target="sigil-target",
            save_target_layout=SaveTargetLayout.FOLDER_EXACT,
        )

        assert switch.normalize_identity(True, identity) == identity

    @pytest.mark.parametrize(
        ("is_switch", "title_id"),
        [
            pytest.param(False, "0100ABCD12340800", id="not-switch"),
            pytest.param(True, "ZZZ", id="not-derivable"),
            pytest.param(True, None, id="no-id"),
        ],
    )
    def test_other_identities_are_left_alone(
        self, is_switch: bool, title_id: str | None
    ) -> None:
        identity = RomIdentity(title_id=title_id)

        assert switch.normalize_identity(is_switch, identity) == identity


class TestTitleIdRegexes:
    def test_a_bare_id_matches_the_plain_regex(self) -> None:
        assert switch.TITLE_ID_REGEX.fullmatch("0100ABCD12340000")

    @pytest.mark.parametrize(
        "value",
        ["0100ABCD1234000", "0100ABCD123400001", "[0100ABCD12340000]", "xyz"],
    )
    def test_anything_else_does_not(self, value: str) -> None:
        assert not switch.TITLE_ID_REGEX.fullmatch(value)

    def test_an_embedded_id_is_found_anywhere_in_a_name(self) -> None:
        assert switch.TITLE_ID_BRACKET_REGEX.search("Game [0100ABCD12340000][v0].nsp")

    def test_a_name_without_one_is_not_matched(self) -> None:
        assert not switch.TITLE_ID_BRACKET_REGEX.search("Game [USA][v0].nsp")
