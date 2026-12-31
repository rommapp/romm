"""Restores through the real sigil binding; every test skips where it isn't built."""

import hmac
import io
import struct
import zipfile
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from tests._zipfile_shim import reload_zipfile
from tests.sigil_cards import (
    PS1_BLOCK,
    SATURN_BLOCK,
    SATURN_CART,
    SATURN_CART_BLOCK,
    SATURN_DATA,
    SATURN_DATA_OFFSET,
    ps1_card,
    saturn_volume,
    xbox_drive,
)

from adapters.services.sigil import SigilGame, SigilService
from adapters.services.sigil_restore import (
    ContainerMismatch,
    RefusalCode,
    RestoreCompanion,
    RestoreTarget,
    SharedContainerRequired,
    SigilRefusal,
    check_restore,
    merge_into_container,
    restore_layouts,
    restore_per_game,
)
from models.platform import Platform
from models.rom import Rom, RomFile
from utils.platform_slugs import UniversalPlatformSlug as UPS

SEGACD_BLOCK = 64
SEGACD_VOLUME = 0x2000


@pytest.fixture
def binding() -> ModuleType:
    module: ModuleType = pytest.importorskip("sigil")
    return module


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def _gf_mul(bits: int, poly: int, a: int, b: int) -> int:
    product = 0
    while b:
        if b & 1:
            product ^= a
        b >>= 1
        a <<= 1
        if a & (1 << bits):
            a ^= poly
    return product


# (bits, polynomial, 1/(alpha+1), alpha powers), as sigil's card_segacd.c has them.
_GF6 = (6, 0x43, 0x3E, (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x03, 0x06))
_GF8 = (8, 0x11D, 0xF4, (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80))
_RS6_LAST = (0x2D, 0x2E, 0x2F, 0x08, 0x11, 0x1A, 0x23, 0x2C)


def _rs_encode(field: tuple[int, int, int, tuple[int, ...]], code: list[int]) -> None:
    bits, poly, inverse, alpha = field
    s0 = s1 = 0
    for i in range(6):
        s0 ^= code[i]
        s1 ^= _gf_mul(bits, poly, code[i], alpha[7 - i])
    code[6] = _gf_mul(bits, poly, s0 ^ s1, inverse)
    code[7] = s0 ^ code[6]


def _rs6_pos(column: int, i: int) -> int:
    if i < 5:
        return column + i * 9
    if i == 5:
        return _RS6_LAST[column]
    return (0x30 if i == 6 else 0x38) + column


def _segacd_block(payload: bytes) -> bytes:
    """A directory block as the Mega CD BIOS protects it: CRC, then two
    Reed-Solomon passes."""
    crc = _crc16(payload)
    buf = (
        bytes([crc >> 8, crc & 0xFF]) + payload + bytes([~crc >> 8 & 0xFF, ~crc & 0xFF])
    )
    out = bytearray(SEGACD_BLOCK)
    for group in range(12):
        value = int.from_bytes(buf[3 * group : 3 * group + 3], "big")
        for k in range(4):
            out[4 * group + k] = ((value >> (18 - 6 * k)) & 0x3F) << 2
    for column in range(8):
        code = [out[_rs6_pos(column, i)] >> 2 for i in range(8)]
        _rs_encode(_GF6, code)
        for i in range(8):
            at = _rs6_pos(column, i)
            out[at] = (code[i] << 2) | (out[at] & 3)
    for column in range(8):
        code = [
            sum(((out[column + 8 * r] >> (7 - j)) & 1) << (7 - r) for r in range(8))
            for j in range(8)
        ]
        _rs_encode(_GF8, code)
        for r in range(8):
            out[column + 8 * r] = sum(
                ((code[j] >> (7 - r)) & 1) << (7 - j) for j in range(8)
            )
    return bytes(out)


def segacd_volume(saves: list[tuple[str, int, int]]) -> bytes:
    """An 8 KiB Sega CD backup RAM volume: `saves` is (name, blocks, fill byte) each."""
    blocks = SEGACD_VOLUME // SEGACD_BLOCK
    volume = bytearray(SEGACD_VOLUME)
    directory: dict[int, bytearray] = {}
    start = 1
    for slot, (name, count, fill) in enumerate(saves):
        volume[start * SEGACD_BLOCK : (start + count) * SEGACD_BLOCK] = (
            bytes([fill]) * count * SEGACD_BLOCK
        )
        entry = name.encode("ascii").ljust(11, b"\0") + b"\0"
        entry += struct.pack(">HH", start, count)
        half = 0 if slot & 1 else 16
        directory.setdefault(blocks - 2 - slot // 2, bytearray(32))[
            half : half + 16
        ] = entry
        start += count
    for block, payload in directory.items():
        volume[block * SEGACD_BLOCK : (block + 1) * SEGACD_BLOCK] = _segacd_block(
            bytes(payload)
        )
    files = len(saves)
    end = blocks - 1 - (files + 1) // 2
    held = 0 if files & 1 else 1
    free = max(end - start - held, 0)
    form = bytearray(SEGACD_BLOCK)
    form[0:11] = b"_" * 11
    form[0x0B:0x10] = b"\0\0\0\0\x40"
    form[0x10:0x18] = struct.pack(">4H", *[free] * 4)
    form[0x18:0x20] = struct.pack(">4H", *[files] * 4)
    form[0x20:0x40] = b"SEGA_CD_ROM\0\1\0\0\0RAM_CARTRIDGE___"
    volume[-SEGACD_BLOCK:] = form
    return bytes(volume)


def saturn_saves(binding: ModuleType, data: bytes, tmp_path: Path) -> dict[str, bytes]:
    """Each save on a Saturn volume by name, with its data bytes."""
    path = tmp_path / "listed.bkr"
    path.write_bytes(data)
    saves: dict[str, bytes] = {}
    for entry in binding.list_card(path).entries:
        start = entry.first_block * SATURN_BLOCK + SATURN_DATA_OFFSET
        saves[entry.name] = data[start : start + SATURN_DATA]
    return saves


def card_saves(binding: ModuleType, data: bytes, tmp_path: Path) -> dict[str, bytes]:
    """Each save on a card or volume by name, with its first block's bytes."""
    path = tmp_path / "listed.card"
    path.write_bytes(data)
    listing = binding.list_card(path)
    block = PS1_BLOCK if listing.format.startswith("ps1") else SEGACD_BLOCK
    return {
        entry.name: data[entry.first_block * block : (entry.first_block + 1) * block]
        for entry in listing.entries
    }


def collected(
    binding: ModuleType,
    game: SigilGame,
    core: str,
    content_path: str,
    files: dict[str, bytes],
    tmp_path: Path,
    **kwargs: object,
) -> bytes:
    """The unit sigil collects from `files`, as a client running sigil uploads it."""
    source = tmp_path / "source"
    source.mkdir(parents=True)
    for name, data in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    unit = binding.collect(game.result, core, content_path, source, **kwargs).data
    assert isinstance(unit, bytes)
    return unit


def cross(binding: ModuleType) -> SigilGame:
    return SigilGame(
        result=binding.SigilResult.persisted("psx", "SLUS-01041", "SLUS-01041", 0),
        game_ids=("SLUS-01041",),
    )


def lunar(binding: ModuleType) -> SigilGame:
    return SigilGame(
        result=binding.SigilResult.persisted("segacd", "", "", 0), game_ids=()
    )


def target(core: str, content_path: str, **options: str) -> RestoreTarget:
    return RestoreTarget(
        core=core, options=options, profile=None, content_path=content_path
    )


def rom_game(
    binding: ModuleType, slug: str, title_id: str = "", save_id: str = ""
) -> SigilGame:
    """A ROM on RomM's `slug` read back through its platform map, so a slug sigil
    doesn't take for that platform fails the test restoring it."""
    rom = Rom(
        id=1,
        fs_name="Game",
        fs_path=f"{slug}/roms",
        title_id=title_id or None,
        save_target=save_id or None,
        platform=Platform(name=slug, slug=slug, fs_slug=slug),
    )
    game = SigilService.stored_game(rom, [])
    assert game is not None
    assert isinstance(game.result, binding.SigilResult)
    return game


@pytest.mark.asyncio
async def test_a_per_game_ps1_card_is_built_from_nothing(binding, tmp_path: Path):
    game = cross(binding)
    card = ps1_card([("BASLUSP01041CROSS", 2)], {1: 0x11})
    unit = collected(
        binding,
        game,
        "pcsx_rearmed",
        "Chrono Cross.cue",
        {"Chrono Cross.srm": card},
        tmp_path,
    )

    restored = await restore_per_game(
        unit, game, target("duckstation", "Chrono Cross.cue", Card1Type="PerGame")
    )

    assert list(restored) == ["memcards/SLUS-01041_1.mcd"]
    saves = card_saves(binding, restored["memcards/SLUS-01041_1.mcd"], tmp_path)
    assert saves == {"BASLUSP01041CROSS": bytes([0x11]) * PS1_BLOCK}


@pytest.mark.asyncio
async def test_a_ds_save_restores_in_each_cores_form(binding):
    """DeSmuME keeps the save then a 122-byte footer, melonDS the save alone."""
    game = rom_game(binding, UPS.NDS)
    save = bytes(range(256)) * 32

    desmume = await restore_per_game(save, game, target("desmume", "Game.nds"))
    melonds = await restore_per_game(save, game, target("melonds", "Game.nds"))

    assert list(desmume) == ["Game.dsv"]
    assert len(desmume["Game.dsv"]) == len(save) + 122
    assert desmume["Game.dsv"][: len(save)] == save
    assert desmume["Game.dsv"][-16:] == b"|-DESMUME SAVE-|"
    assert melonds == {"Game.sav": save}


@pytest.mark.asyncio
async def test_a_shared_card_target_names_the_container(binding, tmp_path: Path):
    game = cross(binding)
    unit = collected(
        binding,
        game,
        "pcsx_rearmed",
        "Chrono Cross.cue",
        {"Chrono Cross.srm": ps1_card([("BASLUSP01041CROSS", 2)])},
        tmp_path,
    )

    with pytest.raises(SharedContainerRequired) as excinfo:
        await restore_per_game(
            unit,
            game,
            target("pcsx_rearmed", "Chrono Cross.cue", pcsx_rearmed_memcard1="shared"),
        )

    assert excinfo.value.container_path == "pcsx-card1.mcd"


@pytest.mark.asyncio
async def test_a_gba_save_restores_at_each_cores_size(binding):
    """gpSP keeps 128 KiB and VBA Next 136 KiB for every chip; mGBA keeps the chip."""
    game = rom_game(binding, UPS.GBA)
    sram = bytes(range(256)) * 128

    gpsp = await restore_per_game(sram, game, target("gpsp", "Game.gba"))
    vba_next = await restore_per_game(sram, game, target("vba_next", "Game.gba"))
    mgba = await restore_per_game(sram, game, target("mgba", "Game.gba"))

    assert gpsp == {"Game.srm": sram + b"\xff" * (128 * 1024 - len(sram))}
    assert list(vba_next) == ["Game.srm"]
    assert len(vba_next["Game.srm"]) == 136 * 1024
    assert vba_next["Game.srm"][: len(sram)] == sram
    assert mgba == {"Game.srm": sram}


@pytest.mark.asyncio
async def test_a_ps1_shared_card_merge_keeps_another_games_save(
    binding, tmp_path: Path
):
    game = cross(binding)
    unit = collected(
        binding,
        game,
        "pcsx_rearmed",
        "Chrono Cross.cue",
        {"Chrono Cross.srm": ps1_card([("BASLUSP01041CROSS", 2)], {1: 0x11, 2: 0x11})},
        tmp_path,
    )
    sent = ps1_card(
        [("BASLUSP01041CROSS", 2), ("BASLUS-00067OTHER", 1)],
        {1: 0x22, 2: 0x22, 3: 0x33},
    )

    restored = await merge_into_container(
        unit,
        game,
        target("pcsx_rearmed", "Chrono Cross.cue", pcsx_rearmed_memcard1="shared"),
        "pcsx-card1.mcd",
        sent,
    )

    assert list(restored) == ["pcsx-card1.mcd"]
    saves = card_saves(binding, restored["pcsx-card1.mcd"], tmp_path)
    assert saves == {
        "BASLUSP01041CROSS": bytes([0x11]) * PS1_BLOCK,
        "BASLUS-00067OTHER": bytes([0x33]) * PS1_BLOCK,
    }


def other_game_unit(binding: ModuleType, tmp_path: Path) -> bytes:
    """A unit holding only the saves of SLUS-00067."""
    other = SigilGame(
        result=binding.SigilResult.persisted("psx", "SLUS-00067", "SLUS-00067", 0),
        game_ids=("SLUS-00067",),
    )
    card = ps1_card([("BASLUS-00067OTHER", 1)], {1: 0x33})
    return collected(
        binding, other, "pcsx_rearmed", "Other.cue", {"Other.srm": card}, tmp_path
    )


@pytest.mark.asyncio
async def test_a_merge_of_another_games_save_is_refused(binding, tmp_path: Path):
    unit = other_game_unit(binding, tmp_path)
    sent = ps1_card([("BASLUSP01041CROSS", 2)], {1: 0x22, 2: 0x22})

    with pytest.raises(SigilRefusal, match="SLUS-00067") as excinfo:
        await merge_into_container(
            unit,
            cross(binding),
            target("pcsx_rearmed", "Cross.cue", pcsx_rearmed_memcard1="shared"),
            "pcsx-card1.mcd",
            sent,
        )

    assert excinfo.value.code is RefusalCode.NOT_FOUND


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("own_unit", "code"),
    [(False, RefusalCode.NOT_FOUND), (True, RefusalCode.NO_SPACE)],
    ids=["another game's save", "the game's save"],
)
async def test_a_merge_into_a_full_card_says_what_is_wrong(
    binding, tmp_path: Path, own_unit: bool, code: RefusalCode
):
    game = cross(binding)
    if own_unit:
        card = ps1_card([("BASLUSP01041CROSS", 2)])
        unit = collected(
            binding, game, "pcsx_rearmed", "Cross.cue", {"Cross.srm": card}, tmp_path
        )
    else:
        unit = other_game_unit(binding, tmp_path)

    with pytest.raises(SigilRefusal) as excinfo:
        await merge_into_container(
            unit,
            game,
            target("pcsx_rearmed", "Cross.cue", pcsx_rearmed_memcard1="shared"),
            "pcsx-card1.mcd",
            ps1_card([("BASLUS-00099FULL", 15)]),
        )

    assert excinfo.value.code is code


@pytest.mark.asyncio
async def test_a_download_of_another_games_save_is_refused(binding, tmp_path: Path):
    unit = other_game_unit(binding, tmp_path)

    with pytest.raises(SigilRefusal, match="SLUS-00067") as excinfo:
        await restore_per_game(
            unit,
            cross(binding),
            target("duckstation", "Cross.cue", Card1Type="PerGame"),
        )

    assert excinfo.value.code is RefusalCode.NOT_FOUND


@pytest.mark.asyncio
async def test_a_restore_sigil_credits_to_other_ids_is_refused(monkeypatch):
    """Runs without the binding, on the result sigil gives for such a unit."""
    fake = SimpleNamespace(
        SigilError=ValueError,
        restore=lambda *_args, **_kwargs: SimpleNamespace(
            other_ids=(SimpleNamespace(id="SLUS-00067", saves=1),)
        ),
    )
    monkeypatch.setattr("adapters.services.sigil_restore.sigil_binding", lambda: fake)
    game = SigilGame(result=None, game_ids=("SLUS-01041",))

    with pytest.raises(SigilRefusal, match="SLUS-00067") as excinfo:
        await check_restore(b"unit", game, target("pcsx_rearmed", "Cross.cue"))

    assert excinfo.value.code is RefusalCode.NOT_FOUND


def halo_game(binding: ModuleType) -> SigilGame:
    return rom_game(binding, UPS.XBOX, "MS-004", "4D530004")


def xbox_unit(save_id: str, files: dict[str, bytes]) -> bytes:
    """A game's save folders zipped as they sit on the drive's E:."""
    reload_zipfile()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for name, data in files.items():
            archive.writestr(f"UDATA/{save_id.lower()}/{name}", data)
    return out.getvalue()


def xbox_saves(
    binding: ModuleType, game: SigilGame, image: bytes, tmp_path: Path
) -> dict[str, bytes]:
    """The game's files on a drive image, as sigil collects them off it."""
    unit = collected(
        binding,
        game,
        "xemu",
        "Game.iso",
        {"xbox_hdd.qcow2": image},
        tmp_path / f"read-{game.result.save_id}",
        options={"hdd_path": "xbox_hdd.qcow2"},
    )
    with zipfile.ZipFile(io.BytesIO(unit)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.asyncio
async def test_an_xbox_save_names_the_drive_image_the_client_must_send(binding):
    halo = halo_game(binding)
    unit = xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"})

    with pytest.raises(SharedContainerRequired) as excinfo:
        await restore_per_game(
            unit, halo, target("xemu", "Halo (USA).iso", hdd_path="/games/my.qcow2")
        )

    assert excinfo.value.container_path == "my.qcow2"

    with pytest.raises(SharedContainerRequired) as excinfo:
        await restore_per_game(unit, halo, target("x1box", "Halo (USA).iso"))

    assert excinfo.value.container_path == "hdd.img"


@pytest.mark.asyncio
async def test_an_xbox_save_for_xemu_needs_the_drive_images_path(binding):
    """xemu has no default drive image, so sigil names the missing setting."""
    halo = halo_game(binding)
    unit = xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"})

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(unit, halo, target("xemu", "Halo (USA).iso"))

    assert excinfo.value.code is RefusalCode.INVALID_ARG
    assert excinfo.value.problem == "hdd_path"


@pytest.mark.asyncio
@pytest.mark.parametrize("core", ["xemu", "x1box"])
async def test_companions_on_an_xbox_drive_keep_their_own_refusal(binding, core: str):
    halo = halo_game(binding)
    unit = xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"})

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            unit,
            halo,
            target(core, "Halo (USA).iso"),
            [RestoreCompanion(game_ids=("EM-009",))],
        )

    assert excinfo.value.code is RefusalCode.INVALID_ARG
    assert excinfo.value.problem == ""
    assert "companions" in str(excinfo.value)


@pytest.mark.asyncio
async def test_an_xbox_drive_merge_changes_only_the_games_saves(
    binding, tmp_path: Path
):
    halo = halo_game(binding)
    flatout = rom_game(binding, UPS.XBOX, "EM-009", "454D0009")
    theirs = {"1A3F1B2E4ADD/options.sav": bytes(range(256)) * 200}
    sent = await merge_into_container(
        xbox_unit("454D0009", theirs),
        flatout,
        target("xemu", "FlatOut (USA).iso"),
        "xbox_hdd.qcow2",
        xbox_drive(),
    )
    old = {"0A1B2C3D4E5F/blam.sav": b"an older checkpoint", "TitleMeta.xbx": b"Halo"}
    sent = await merge_into_container(
        xbox_unit("4D530004", old),
        halo,
        target("xemu", "Halo (USA).iso"),
        "xbox_hdd.qcow2",
        sent["xbox_hdd.qcow2"],
    )
    new = {"0A1B2C3D4E5F/blam.sav": b"checkpoint" * 5000}

    restored = await merge_into_container(
        xbox_unit("4D530004", new),
        halo,
        target("xemu", "Halo (USA).iso"),
        "xbox_hdd.qcow2",
        sent["xbox_hdd.qcow2"],
    )

    assert list(restored) == ["xbox_hdd.qcow2"]
    image = restored["xbox_hdd.qcow2"]
    # The client names its image by sending it, whatever it is called.
    renamed = await merge_into_container(
        xbox_unit("4D530004", new),
        halo,
        target("xemu", "Halo (USA).iso"),
        "my drive.qcow2",
        sent["xbox_hdd.qcow2"],
    )
    assert renamed == {"my drive.qcow2": image}
    assert xbox_saves(binding, halo, image, tmp_path) == {
        f"UDATA/4d530004/{name}": data for name, data in new.items()
    }
    assert xbox_saves(binding, flatout, image, tmp_path) == {
        f"UDATA/454d0009/{name}": data for name, data in theirs.items()
    }


@pytest.mark.asyncio
async def test_a_file_that_is_no_xbox_drive_is_refused_as_damaged(binding):
    halo = halo_game(binding)

    with pytest.raises(SigilRefusal) as excinfo:
        await merge_into_container(
            xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"}),
            halo,
            target("xemu", "Halo (USA).iso"),
            "xbox_hdd.qcow2",
            b"not a drive image",
        )

    assert excinfo.value.code is RefusalCode.DAMAGED
    assert excinfo.value.problem == "xbox_hdd.qcow2"


XBASED_SAVE = "Partition1/UDATA/4d530004/0a1b2c3d4e5f/blam.sav"


def signed_halo(binding: ModuleType) -> SigilGame:
    halo = halo_game(binding)
    key = "00112233445566778899AABBCCDDEEFF"
    return replace(halo, result=replace(halo.result, xbox_signature_key=key))


@pytest.mark.asyncio
async def test_an_xbox_save_is_signed_again_for_xbased(binding, tmp_path: Path):
    """xbased signs with a key of zeros, while a unit's saves are signed with the disc's key."""
    halo = signed_halo(binding)
    data = b"checkpoint" * 50
    save = data + hmac.digest(bytes(16), data, "sha1")
    unit = collected(
        binding, halo, "xbased", "Halo (USA).iso", {XBASED_SAVE: save}, tmp_path
    )
    with zipfile.ZipFile(io.BytesIO(unit)) as archive:
        (stored,) = (archive.read(name) for name in archive.namelist())

    restored = await restore_per_game(unit, halo, target("xbased", "Halo (USA).iso"))

    assert stored[: len(data)] == data
    assert stored != save
    assert restored == {XBASED_SAVE: save}


@pytest.mark.asyncio
async def test_an_xbox_save_for_xbased_needs_the_discs_signature_key(binding):
    unit = xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"})

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            unit, halo_game(binding), target("xbased", "Halo (USA).iso")
        )

    assert excinfo.value.code is RefusalCode.NEEDS_KEY
    assert excinfo.value.problem == "xbox_signature_key"
    assert "recalculating its hashes" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_console_locked_xbox_save_for_xemu_needs_the_eeprom(binding):
    unit = io.BytesIO(xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint"}))
    with zipfile.ZipFile(unit, "a") as archive:
        archive.comment = b"sigil xbox-locked-zero"

    with pytest.raises(SigilRefusal) as excinfo:
        await merge_into_container(
            unit.getvalue(),
            signed_halo(binding),
            target("xemu", "Halo (USA).iso"),
            "xbox_hdd.qcow2",
            xbox_drive(),
        )

    assert excinfo.value.code is RefusalCode.NEEDS_KEY
    assert excinfo.value.problem == "eeprom_path"
    assert "EEPROM" in str(excinfo.value)


@pytest.mark.asyncio
async def test_an_xbox_save_sigil_cannot_sign_again_is_refused(binding):
    unit = xbox_unit("4D530004", {"0A1B2C3D4E5F/blam.sav": b"checkpoint" * 50})

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            unit, signed_halo(binding), target("xbased", "Halo (USA).iso")
        )

    assert excinfo.value.code is RefusalCode.CRYPTO
    assert excinfo.value.problem == "UDATA/4d530004/0A1B2C3D4E5F/blam.sav"
    assert "signed again" in str(excinfo.value)


@pytest.mark.asyncio
async def test_an_n64_save_restores_under_gopher64s_name(binding):
    sha256 = "5C" * 32
    game = SigilGame(
        result=binding.SigilResult.persisted(
            "n64", "NZTE", "NZTE", 0, n64_sha256=sha256, n64_gopher64_name="ZIP TEST"
        ),
        game_ids=("NZTE",),
    )
    sram = bytes(range(256)) * 128

    restored = await restore_per_game(
        sram, game, replace(target("gopher64", "Game.z64"), unit_name="Game.sra")
    )

    assert list(restored) == [f"saves/ZIP TEST-{sha256}.sra"]
    # A unit's SRAM has each 32-bit word reversed; Gopher64 keeps the N64's order.
    (written,) = restored.values()
    assert written == b"".join(sram[i : i + 4][::-1] for i in range(0, len(sram), 4))


@pytest.mark.asyncio
async def test_a_segacd_volume_merge_replaces_only_the_games_save(
    binding, tmp_path: Path
):
    game = lunar(binding)
    unit = collected(
        binding,
        game,
        "genesis_plus_gx",
        "Lunar (USA).cue",
        {"scd_U.brm": segacd_volume([("LUNAR_SAVE1", 2, 0x11)])},
        tmp_path,
        claimed=["LUNAR_SAVE1"],
    )
    sent = segacd_volume([("OTHER_GAME1", 1, 0x33), ("LUNAR_SAVE1", 2, 0x22)])

    restored = await merge_into_container(
        unit, game, target("genesis_plus_gx", "Lunar (USA).cue"), "scd_U.brm", sent
    )

    saves = card_saves(binding, restored["scd_U.brm"], tmp_path)
    assert saves == {
        "OTHER_GAME1": bytes([0x33]) * SEGACD_BLOCK,
        "LUNAR_SAVE1": bytes([0x11]) * SEGACD_BLOCK,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slug", "core"),
    [
        (UPS.GENESIS, "genesis_plus_gx"),
        (UPS.SEGA32, "genesis_plus_gx"),
        (UPS.SMS, "picodrive"),
        (UPS.GAMEGEAR, "picodrive"),
    ],
)
async def test_a_sega_cart_save_restores_in_the_cores_form(
    binding, slug: str, core: str
):
    """genesis_plus_gx saves up to the last byte that isn't 0xFF; picodrive keeps a
    Master System or Game Gear cart's 32 KiB, padded here with 0xFF."""
    game = rom_game(binding, slug)
    ram = bytes(i % 255 for i in range(8 * 1024))

    restored = await restore_per_game(
        ram + b"\xff" * (8 * 1024), game, target(core, "Game.bin")
    )

    padding = b"\xff" * (32 * 1024 - len(ram)) if core == "picodrive" else b""
    assert restored == {"Game.srm": ram + padding}


def pizza_boy_game(**cart_ram: int) -> SigilGame:
    """A scanned Genesis game, read back from its stored columns."""
    rom = Rom(
        id=1,
        fs_name="Game.md",
        fs_path="genesis/roms",
        platform=Platform(name="Genesis", slug=UPS.GENESIS, fs_slug="genesis"),
    )
    file = RomFile(
        file_name="Game.md", file_path="genesis/roms", sigil_features=0, **cart_ram
    )
    game = SigilService.stored_game(rom, [file])
    assert game is not None
    return game


@pytest.mark.asyncio
async def test_a_genesis_save_is_packed_for_pizza_boy(binding):
    game = pizza_boy_game(
        genesis_ram_type=0xF820, genesis_ram_start=0x200001, genesis_ram_end=0x203FFF
    )
    ram = bytes(i % 251 for i in range(8 * 1024))
    unit = b"".join(bytes([0xFF, byte]) for byte in ram)

    restored = await restore_per_game(
        unit, game, target("pizzaboysc_standalone", "Game.md")
    )

    assert restored == {"Game.sav": ram}


@pytest.mark.asyncio
async def test_a_genesis_save_for_pizza_boy_needs_the_carts_save_ram(binding):
    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            b"\xff\x42" * (8 * 1024),
            pizza_boy_game(),
            target("pizzaboysc_standalone", "Game.md"),
        )

    assert excinfo.value.code is RefusalCode.INVALID_ARG
    assert "recalculating its hashes" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_cart_pizza_boy_saves_another_way_is_unsupported(binding):
    eeprom = pizza_boy_game(
        genesis_ram_type=0xE840, genesis_ram_start=0x200001, genesis_ram_end=0x200001
    )

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            b"\xff\x42" * (8 * 1024),
            eeprom,
            target("pizzaboysc_standalone", "Game.md"),
        )

    assert excinfo.value.code is RefusalCode.UNSUPPORTED_FORMAT


@pytest.mark.asyncio
async def test_a_segacd_volume_of_another_region_is_refused(binding, tmp_path: Path):
    game = lunar(binding)
    unit = collected(
        binding,
        game,
        "genesis_plus_gx",
        "Lunar (USA).cue",
        {"scd_U.brm": segacd_volume([("LUNAR_SAVE1", 2, 0x11)])},
        tmp_path,
        claimed=["LUNAR_SAVE1"],
    )
    sent = segacd_volume([("OTHER_GAME1", 1, 0x33)])

    with pytest.raises(ContainerMismatch) as excinfo:
        await merge_into_container(
            unit, game, target("genesis_plus_gx", "Lunar (USA).cue"), "scd_E.brm", sent
        )
    assert excinfo.value.written == ("scd_U.brm",)
    assert excinfo.value.options == {"genesis_plus_gx_region_detect": None}

    forced = await merge_into_container(
        unit,
        game,
        target(
            "genesis_plus_gx", "Lunar (USA).cue", genesis_plus_gx_region_detect="pal"
        ),
        "scd_E.brm",
        sent,
    )
    assert set(card_saves(binding, forced["scd_E.brm"], tmp_path)) == {
        "OTHER_GAME1",
        "LUNAR_SAVE1",
    }


def saturn_game(binding: ModuleType, *game_ids: str) -> SigilGame:
    return SigilGame(
        result=binding.SigilResult.persisted("saturn", "", "", 0), game_ids=game_ids
    )


@pytest.mark.asyncio
async def test_a_shared_saturn_volume_merge_keeps_a_companions_save(
    binding, tmp_path: Path
):
    rayman = saturn_game(binding)
    unit = collected(
        binding,
        rayman,
        "mednafen_saturn",
        "Rayman (USA) (R2).cue",
        {"Rayman (USA) (R2).bkr": saturn_volume([("RAYMAN_NTS", 0x11)])},
        tmp_path / "rayman",
        options={"beetle_saturn_save_method": "mednafen"},
    )
    sent = saturn_volume(
        [("RAYMAN_NTS", 0x22), ("THREE_DIRTY", 0x44), ("PANDRA_ZWEI", 0x55)]
    )

    restored = await merge_into_container(
        unit,
        rayman,
        target(
            "mednafen_saturn",
            "Rayman (USA) (R2).cue",
            beetle_saturn_save_method="mednafen",
            beetle_saturn_shared_int="enabled",
        ),
        "mednafen_saturn_libretro_shared.bkr",
        sent,
        [RestoreCompanion(game_ids=("T-30401H",))],
    )

    saves = saturn_saves(
        binding, restored["mednafen_saturn_libretro_shared.bkr"], tmp_path
    )
    assert saves == {
        "RAYMAN_NTS": bytes([0x11]) * SATURN_DATA,
        "THREE_DIRTY": bytes([0x44]) * SATURN_DATA,
        "PANDRA_ZWEI": bytes([0x55]) * SATURN_DATA,
    }


@pytest.mark.asyncio
async def test_a_volume_the_core_keeps_no_file_for_is_refused_by_name(
    binding, tmp_path: Path
):
    """A save the core keeps no file for is refused, not asked of the client."""
    rayman = saturn_game(binding)
    unit = collected(
        binding,
        rayman,
        "mednafen_saturn",
        "Rayman (USA) (R2).cue",
        {
            "Rayman (USA) (R2).srm": saturn_volume([("RAYMAN_NTS", 0x11)]),
            "Rayman (USA) (R2).bcr": saturn_volume(
                [("RAYMAN_CRT", 0x22)], SATURN_CART, SATURN_CART_BLOCK
            ),
        },
        tmp_path,
    )

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(unit, rayman, target("yabause", "Rayman (USA) (R2).cue"))

    assert excinfo.value.code is RefusalCode.NO_TARGET
    assert excinfo.value.problem == "cart.ram"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("core", "save_id", "written"),
    [
        (
            "dolphin",
            "525a4445",
            "User/Wii/title/00010000/525a4445/data/rs_save.dat",
        ),
        (
            "dolphin_standalone",
            "00010001/574b5445",
            "Wii/title/00010001/574b5445/data/rs_save.dat",
        ),
    ],
)
async def test_a_wii_unit_is_restored_under_its_title_category(
    binding, core: str, save_id: str, written: str
):
    code = save_id.rpartition("/")[2]
    reload_zipfile()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"{code}/data/rs_save.dat", b"wii save")
    game = SigilGame(
        result=binding.SigilResult.persisted("wii", code.upper(), save_id, 0),
        game_ids=(code.upper(),),
    )

    restored = await restore_per_game(buffer.getvalue(), game, target(core, "Game.rvz"))

    assert restored == {written: b"wii save"}


@pytest.mark.asyncio
async def test_a_3ds_save_keeps_its_empty_folders(binding):
    """Mario Kart 7 reports its save as corrupted without its two empty folders."""
    reload_zipfile()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("00040000/00030800/data/00000001/system1.dat", b"system one")
        zf.writestr("00040000/00030800/data/00000001/replay/", b"")
        zf.writestr("00040000/00030800/data/00000001/replay_/", b"")
    game = SigilGame(
        result=binding.SigilResult.persisted(
            "3ds", "0004000000030800", "00040000/00030800", 0
        ),
        game_ids=("0004000000030800",),
    )

    restored = await restore_per_game(
        buffer.getvalue(), game, target("azahar", "MK7.3ds")
    )

    save = f"sdmc/Nintendo 3DS/{'0' * 32}/{'0' * 32}/title/00040000/00030800/data/00000001/"
    assert restored == {
        f"{save}system1.dat": b"system one",
        f"{save}replay/": b"",
        f"{save}replay_/": b"",
    }


def xbox_360_header(title_id: int, name: str, file: str) -> bytes:
    """A save's header as Xenia Edge writes it: XCONTENT_AGGREGATE_DATA, big-endian
    (Edge's content_manager.h at 4ad875a)."""
    header = bytearray(0x148)
    struct.pack_into(">II", header, 0, 1, 1)
    display = name.encode("utf-16-be")
    header[0x008 : 0x008 + len(display)] = display
    header[0x108 : 0x108 + len(file)] = file.encode("ascii")
    struct.pack_into(">I", header, 0x140, title_id)
    return bytes(header)


@pytest.mark.asyncio
async def test_an_xbox_360_save_restores_under_the_profile_asked(binding):
    """A unit names no XUID, so its saves go under the profile the request picks."""
    game = rom_game(binding, UPS.XBOX360, "4D530AA4", "4D530AA4")
    header = xbox_360_header(0x4D530AA4, "Forza Profile", "ForzaProfile")
    data = bytes(range(256)) * 4
    reload_zipfile()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("4D530AA4/00000001/ForzaProfile/profile.dat", data)
        archive.writestr("4D530AA4/Headers/00000001/ForzaProfile.header", header)
    unit = out.getvalue()
    edge = RestoreTarget(
        core="xenia_edge",
        options={},
        profile="E030000043414231",
        content_path="Forza Horizon 2.iso",
    )

    restored = await restore_per_game(unit, game, edge)

    saves = "content/E030000043414231/4D530AA4"
    assert restored == {
        f"{saves}/00000001/ForzaProfile/profile.dat": data,
        f"{saves}/Headers/00000001/ForzaProfile.header": header,
    }
    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(unit, game, replace(edge, profile=None))
    assert excinfo.value.code is RefusalCode.NO_TARGET


@pytest.mark.asyncio
async def test_a_ps4_save_restores_under_the_user_asked(binding):
    """The save folder is the one the game names, which can be another release's id."""
    game = rom_game(binding, UPS.PS4, "CUSA03173", "CUSA00207")
    reload_zipfile()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("CUSA00207/SPRJ0005/userdata0000", b"save")
    unit = out.getvalue()
    player_one = RestoreTarget(
        core="shadps4", options={}, profile="1000", content_path="eboot.bin"
    )

    restored = await restore_per_game(unit, game, player_one)

    assert restored == {
        "home/1000/savedata/CUSA00207/SPRJ0005/userdata0000": b"save",
    }
    for profile, code in (
        (None, RefusalCode.NO_TARGET),
        ("player1", RefusalCode.INVALID_ARG),
    ):
        with pytest.raises(SigilRefusal) as excinfo:
            await restore_per_game(unit, game, replace(player_one, profile=profile))
        assert excinfo.value.code is code


@pytest.mark.parametrize(
    ("platform", "core"),
    [
        ("n64", "gopher64"),
        ("dreamcast", "redream"),
        ("xbox", "xbased"),
        ("genesis", "pizzaboysc_standalone"),
        ("ps4", "shadps4"),
    ],
)
def test_layouts_list_the_standalone_emulator(binding, platform: str, core: str):
    assert core in {row.id for row in restore_layouts(platform)}


def test_layouts_name_the_region_option(binding):
    rows = restore_layouts("segacd")

    assert rows[0].id == "libretro"
    gpgx = next(row for row in rows if row.id == "genesis_plus_gx")
    assert gpgx.region_option == "genesis_plus_gx_region_detect"


def gb_clock_game(binding: ModuleType) -> SigilGame:
    return SigilGame(
        result=binding.SigilResult.persisted("gbc", "", "", binding.FEATURE_RTC),
        game_ids=(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("core", "sizes"),
    [
        ("mgba_standalone", {"game.sav": 32768 + 48}),
        ("gambatte", {"game.srm": 32768, "game.rtc": 8}),
    ],
)
async def test_a_gb_clock_is_written_in_the_cores_format(
    binding, tmp_path: Path, core: str, sizes: dict[str, int]
):
    game = gb_clock_game(binding)
    ram = b"s" * 32768
    unit = collected(
        binding,
        game,
        "gambatte",
        "game.gbc",
        {"game.srm": ram, "game.rtc": b"\x07" * 48},
        tmp_path,
    )

    restored = await restore_per_game(unit, game, target(core, "game.gbc"))

    assert {path: len(data) for path, data in restored.items()} == sizes
    primary = next(path for path in restored if not path.endswith(".rtc"))
    assert restored[primary][: len(ram)] == ram


@pytest.mark.asyncio
async def test_companions_on_a_cartridge_are_refused(binding, tmp_path: Path):
    game = gb_clock_game(binding)
    unit = collected(
        binding,
        game,
        "gambatte",
        "game.gbc",
        {"game.srm": b"s" * 32768, "game.rtc": b"\x07" * 48},
        tmp_path,
    )

    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(
            unit,
            game,
            target("gambatte", "game.gbc"),
            [RestoreCompanion(game_ids=("OTHER",))],
        )

    assert excinfo.value.code is RefusalCode.INVALID_ARG
    assert "memory cards and volumes" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_one_file_n64_unit_named_as_another_save_type_is_refused(binding):
    game = SigilGame(
        result=binding.SigilResult.persisted("n64", "", "", 0), game_ids=()
    )
    sram = bytes(range(256)) * 128
    as_sram = replace(
        target("mupen64plus_next", "Game.z64"),
        unit_name="Game [2026-12-18_10-00-00-000].sra",
    )
    as_eeprom = replace(as_sram, unit_name="Game.eep")

    restored = await restore_per_game(sram, game, as_sram)
    with pytest.raises(SigilRefusal) as excinfo:
        await restore_per_game(sram, game, as_eeprom)

    assert list(restored) == ["Game.srm"]
    assert excinfo.value.code is RefusalCode.UNSUPPORTED_FORMAT


@pytest.mark.asyncio
async def test_a_check_restore_refuses_what_a_restore_refuses(binding):
    game = SigilGame(
        result=binding.SigilResult.persisted("n64", "", "", 0), game_ids=()
    )
    sram = bytes(range(256)) * 128
    as_sram = replace(target("mupen64plus_next", "Game.z64"), unit_name="Game.sra")

    await check_restore(sram, game, as_sram)
    with pytest.raises(SigilRefusal) as excinfo:
        await check_restore(sram, game, replace(as_sram, unit_name="Game.eep"))

    assert excinfo.value.code is RefusalCode.UNSUPPORTED_FORMAT


def test_a_zip_unit_lists_each_volume(binding, tmp_path: Path):
    from adapters.services.sigil_restore import _unit_save_names

    reload_zipfile()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("a.brm", segacd_volume([("FIRST_SAVE1", 1, 1)]))
        zf.writestr("clock.rtc", b"\0" * 8)
        zf.writestr("b.brm", segacd_volume([("SECOND_SAV1", 1, 2)]))

    assert _unit_save_names(buffer.getvalue(), tmp_path) == [
        "FIRST_SAVE1",
        "SECOND_SAV1",
    ]


def test_a_zip_unit_skips_a_volume_over_the_card_cap(
    binding, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from adapters.services import sigil_restore

    reload_zipfile()
    small = segacd_volume([("FIRST_SAVE1", 1, 1)])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.brm", small)
        zf.writestr("bomb.brm", b"\0" * (len(small) * 4))
    monkeypatch.setattr(sigil_restore, "MEMORY_CARD_MAX_BYTES", len(small))

    assert sigil_restore._unit_save_names(buffer.getvalue(), tmp_path) == [
        "FIRST_SAVE1"
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.brm"]
