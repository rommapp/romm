from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from adapters.services.sigil import SigilGame
from adapters.services.sigil_restore import (
    RefusalCode,
    SharedContainerRequired,
    SigilRefusal,
)
from handler.snapshots import restore
from handler.snapshots.restore import (
    ConversionUnavailable,
    NativeUnitRejected,
    check_native_unit,
)
from models.platform import Platform
from models.rom import Rom

CORE = "mupen64plus_next"


def rom_on(slug: str) -> Rom:
    return Rom(
        id=1,
        fs_name="Game.z64",
        fs_path=f"{slug}/roms",
        platform=Platform(name=slug, slug=slug, fs_slug=slug),
    )


@pytest.fixture
def restore_per_game(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    game = SigilGame(result=cast(Any, SimpleNamespace(platform="n64")), game_ids=())
    monkeypatch.setattr(restore, "_stored_game", lambda rom: (game, []))
    monkeypatch.setattr(
        restore, "restore_layouts", lambda platform: (SimpleNamespace(id=CORE),)
    )
    mock = AsyncMock(return_value={})
    monkeypatch.setattr(restore, "restore_per_game", mock)
    return mock


async def check(rom: Rom, core: str = CORE) -> None:
    await check_native_unit(rom, None, core, b"save", "Game.eep")


@pytest.mark.asyncio
async def test_bytes_sigil_reads_as_the_cores_save_pass(restore_per_game: AsyncMock):
    await check(rom_on("n64"))

    restore_per_game.assert_awaited_once()
    assert restore_per_game.await_args is not None
    assert restore_per_game.await_args.args[2].unit_name == "Game.eep"


@pytest.mark.asyncio
async def test_bytes_of_another_save_type_are_rejected_naming_the_file(
    restore_per_game: AsyncMock,
):
    restore_per_game.side_effect = SigilRefusal(
        RefusalCode.UNSUPPORTED_FORMAT, "unsupported format", "Game.eep"
    )

    with pytest.raises(NativeUnitRejected) as excinfo:
        await check(rom_on("n64"))

    assert str(excinfo.value) == f"Game.eep isn't a {CORE} save: unsupported format"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        SigilRefusal(RefusalCode.NO_TARGET, "no target"),
        SigilRefusal(RefusalCode.AMBIGUOUS, "pick a profile"),
        SigilRefusal(RefusalCode.INVALID_ARG, "option needed"),
        SigilRefusal(RefusalCode.CONFLICT, "conflict"),
        SharedContainerRequired("shared.mcd"),
    ],
    ids=["no target", "ambiguous", "invalid arg", "conflict", "shared container"],
)
async def test_a_refusal_about_the_target_passes(
    restore_per_game: AsyncMock, refusal: Exception
):
    restore_per_game.side_effect = refusal

    await check(rom_on("n64"))


@pytest.mark.asyncio
async def test_a_platform_served_as_stored_is_not_restored(restore_per_game: AsyncMock):
    await check(rom_on("snes"))

    restore_per_game.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_core_without_a_layout_row_is_not_restored(
    restore_per_game: AsyncMock,
):
    await check(rom_on("n64"), core="some-emulator")

    restore_per_game.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_server_without_sigil_does_not_check(
    restore_per_game: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    def unavailable(rom: Rom) -> None:
        raise ConversionUnavailable()

    monkeypatch.setattr(restore, "_stored_game", unavailable)

    await check(rom_on("n64"))

    restore_per_game.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_layout_lookup_sigil_refuses_does_not_check(
    restore_per_game: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    class SigilError(Exception):
        pass

    def refused(platform: str) -> None:
        raise SigilError()

    monkeypatch.setattr(
        restore, "sigil_binding", lambda: SimpleNamespace(SigilError=SigilError)
    )
    monkeypatch.setattr(restore, "restore_layouts", refused)

    await check(rom_on("n64"))

    restore_per_game.assert_not_awaited()
