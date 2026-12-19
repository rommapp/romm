import pytest

from islands.snapshots.content.neutral import NeutralUnitRejected, check_neutral_unit


@pytest.mark.parametrize(
    "platform,members",
    [
        ("gb", ["Pokemon Red.srm"]),
        ("gbc", ["save.sram", "clock.rtc"]),
        ("snes", ["Chrono Trigger (USA).srm"]),
        ("nes", ["Zelda.srm"]),
        ("n64", ["eeprom", "pak1"]),
        ("n64", ["Super Mario 64 (USA).eep"]),
        ("n64", ["Mario Kart 64 (USA)_Cont_1.mpk"]),
        ("n64", ["Paper Mario (USA).fla", "Paper Mario (USA)_Cont_1.mpk"]),
        ("nds", ["Mario Kart DS.dsv"]),
        ("saturn", ["Panzer Dragoon Saga (USA).bcr"]),
        ("dc", ["vmu_B1.bin"]),
        ("psx", ["anything.mcd"]),
        ("genesis", ["Sonic The Hedgehog 3 (USA).srm"]),
        ("lynx", ["Chip's Challenge (USA).sav"]),
    ],
)
def test_any_named_unit_passes_where_a_neutral_form_exists(
    platform: str, members: list[str]
):
    check_neutral_unit(platform, members)


@pytest.mark.parametrize(
    "platform,members",
    [
        ("fds", ["save.sram"]),
        ("arcade", ["nvram"]),
        ("gba", []),
    ],
)
def test_a_platform_without_a_neutral_form_or_an_empty_unit_is_refused(
    platform: str, members: list[str]
):
    with pytest.raises(NeutralUnitRejected):
        check_neutral_unit(platform, members)
