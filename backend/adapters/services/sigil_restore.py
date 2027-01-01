"""Restore a stored save unit as the files an emulator reads, through sigil."""

import asyncio
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from adapters.services.sigil import SigilGame, sigil_binding
from handler.filesystem.assets_handler import UnsafeArchive, unpack_save_unit
from utils.memory_cards import MEMORY_CARD_MAX_BYTES

# Saves on these carry no game id, so a merge claims the unit's save names.
VOLUME_PLATFORMS: Final = frozenset({"saturn", "segacd", "dreamcast"})

# Layouts whose files take their form from the cart's save RAM.
_CART_RAM_LAYOUTS: Final = frozenset({"pizzaboysc_standalone"})


class RefusalCode(StrEnum):
    """Why sigil refused a restore, by its error code's name."""

    CONFLICT = "CONFLICT"
    UNCOLLECTED = "UNCOLLECTED"
    EXISTS = "EXISTS"
    DAMAGED = "DAMAGED"
    REGION = "REGION"
    NO_SPACE = "NO_SPACE"
    NOT_FOUND = "NOT_FOUND"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    NO_TARGET = "NO_TARGET"
    AMBIGUOUS = "AMBIGUOUS"
    INVALID_ARG = "INVALID_ARG"
    NEEDS_KEY = "NEEDS_KEY"
    CRYPTO = "CRYPTO"
    IO = "IO"
    OTHER = "OTHER"


_WORD_START: Final = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _refusal_code(exc: Exception) -> RefusalCode:
    """The code a sigil error class is named after: `SigilNoSpaceError` is `NO_SPACE`."""
    name = type(exc).__name__.removeprefix("Sigil").removesuffix("Error")
    code = _WORD_START.sub("_", name).upper()
    return RefusalCode.__members__.get(code, RefusalCode.OTHER)


@dataclass(frozen=True)
class RestoreTarget:
    """The emulator a restore writes for.

    Attributes:
        core: sigil's layout id, a libretro core name or an emulator id.
        content_path: the ROM file name the emulator loads; `{stem}` comes from it.
        unit_name: the stored save's file name, which sigil uses to place a lone
            N64 pak or a volume and to choose the byte order of N64 SRAM and flash.
    """

    core: str
    options: Mapping[str, str]
    profile: str | None
    content_path: str
    unit_name: str | None = None


@dataclass(frozen=True)
class RestoreCompanion:
    """A game whose saves the restored game reads, stored in the restored game's unit."""

    game_ids: tuple[str, ...]


@dataclass(frozen=True)
class RestoreProfile:
    id: str
    name: str


# The files a restore produced, by path relative to the emulator's save root. An
# empty folder in the save is listed as its path ending in "/", with empty bytes.
RestoredFiles = dict[str, bytes]


class SaveRestoreError(Exception):
    """A restore that produced nothing to serve."""


class SigilRefusal(SaveRestoreError):
    """Sigil refused the restore and wrote nothing."""

    def __init__(
        self,
        code: RefusalCode,
        message: str,
        problem: str = "",
        profiles: tuple[RestoreProfile, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.problem = problem
        self.profiles = profiles


class SharedContainerRequired(SaveRestoreError):
    """The target is a card, volume or drive image every game shares, so the client must send its own."""

    def __init__(self, container_path: str) -> None:
        super().__init__(
            f"{container_path} is shared by every game: send it to merge this "
            "game's saves into it"
        )
        self.container_path = container_path


class ContainerMismatch(SaveRestoreError):
    """The restore wrote somewhere other than the container the client sent."""

    def __init__(
        self,
        container_path: str,
        written: tuple[str, ...],
        options: Mapping[str, str | None],
    ) -> None:
        hint = ", ".join(
            f"{key}={value}" if value is not None else key
            for key, value in options.items()
        )
        super().__init__(
            f"The restore wrote {', '.join(written)}, not {container_path}"
            + (f"; the option that selects the file is {hint}" if hint else "")
        )
        self.container_path = container_path
        self.written = written
        self.options = dict(options)


def _binding() -> Any:
    binding = sigil_binding()
    if binding is None:
        raise SaveRestoreError("sigil isn't installed")
    return binding


def _lacks_cart_ram(game: SigilGame, target: RestoreTarget) -> bool:
    """Whether the layout needs a Genesis cart's save RAM and none is stored."""
    return (
        target.core in _CART_RAM_LAYOUTS
        and game.result.platform == "genesis"
        and not game.result.genesis_ram_type
    )


def _refusal(
    exc: Exception,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion],
) -> SigilRefusal:
    code = _refusal_code(exc)
    message = str(exc)
    problem = getattr(exc, "problem", "")
    if code is RefusalCode.UNSUPPORTED_FORMAT and _lacks_cart_ram(game, target):
        # The game is missing a value, which says nothing about the save's bytes.
        code = RefusalCode.INVALID_ARG
        message = (
            "this cart's save RAM layout isn't known, and recalculating its hashes "
            "reads the layout from the ROM's header, if the header gives one"
        )
    elif code is RefusalCode.INVALID_ARG and companions:
        message = (
            "companions only go on memory cards and volumes, and this emulator "
            "keeps its saves on neither"
        )
    elif code is RefusalCode.NEEDS_KEY and problem == "xbox_signature_key":
        message = (
            "no signature key is stored for this game, and recalculating its hashes "
            "reads the key from the disc"
        )
    elif code is RefusalCode.NEEDS_KEY:
        message = (
            "the save is locked to a console, and signing it for this emulator "
            "needs the emulator's EEPROM"
        )
    elif code is RefusalCode.CRYPTO:
        message = "the save holds files that can't be signed again for this emulator"
    profiles = tuple(
        RestoreProfile(id=p.id, name=p.name) for p in getattr(exc, "profiles", ())
    )
    return SigilRefusal(code, message, problem, profiles)


def _files_under(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    )


def _empty_folders_under(root: Path) -> list[str]:
    return sorted(
        f"{path.relative_to(root).as_posix()}/"
        for path in root.rglob("*")
        if path.is_dir() and not any(path.iterdir())
    )


def _sync_kwargs(game: SigilGame, target: RestoreTarget, root: Path) -> dict[str, Any]:
    return {
        "game": game.result,
        "core": target.core,
        "content_path": target.content_path,
        "save_root": root,
        "options": dict(target.options),
        "game_ids": game.game_ids,
        "profile": target.profile,
    }


def _locate(
    binding: Any,
    game: SigilGame,
    target: RestoreTarget,
    root: Path,
    listing: Sequence[str] | None = None,
) -> Any:
    return binding.locate_saves(
        game.result,
        target.core,
        target.content_path,
        save_root=root,
        listing=listing,
        options=dict(target.options),
        profile=target.profile,
    )


def _shared_file(
    binding: Any, game: SigilGame, target: RestoreTarget, root: Path, path: str
) -> bool:
    """Whether sigil counts `path` under the save root as a file every game shares."""
    try:
        located = _locate(binding, game, target, root, listing=[path])
    except binding.SigilError:
        return False
    return path in located.unkeyed


def _restore(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    root: Path,
    companions: Sequence[RestoreCompanion],
    *,
    state: bytes | None = None,
    overwrite_local: bool = False,
) -> None:
    """Restore a unit under `root`.

    Raises:
        SigilRefusal: sigil refused, or the unit holds only another game's saves.
    """
    binding = _binding()
    try:
        restored = binding.restore(
            unit,
            **_sync_kwargs(game, target, root),
            companions=[
                binding.SigilCompanion(game_ids=c.game_ids) for c in companions
            ],
            state=state,
            overwrite_local=overwrite_local,
            unit_name=target.unit_name,
        )
    except binding.SigilError as exc:
        raise _refusal(exc, game, target, companions) from exc
    # Sigil writes the other game's saves as this game's, replacing its own on a card.
    if restored.other_ids:
        ids = ", ".join(other.id for other in restored.other_ids)
        raise SigilRefusal(
            RefusalCode.NOT_FOUND,
            f"the save holds nothing for this game, only saves for {ids}",
        )


def _restore_per_game(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion],
) -> RestoredFiles:
    binding = _binding()
    with tempfile.TemporaryDirectory(prefix="romm-restore-") as tmp:
        root = Path(tmp)
        try:
            _restore(unit, game, target, root, companions)
        except SigilRefusal as refusal:
            # A missing file every game shares must come from the client.
            if (
                refusal.code is RefusalCode.NO_TARGET
                and refusal.problem
                and _shared_file(binding, game, target, root, refusal.problem)
            ):
                raise SharedContainerRequired(refusal.problem) from refusal
            raise
        written = _files_under(root)
        if not written:
            raise SigilRefusal(RefusalCode.NOT_FOUND, "The restore wrote no files")
        try:
            located = _locate(binding, game, target, root)
        except binding.SigilError as exc:
            raise _refusal(exc, game, target, companions) from exc
        # `unkeyed` holds the shared files under the root: what restore wrote
        # there is a card or volume every game keeps its saves on.
        shared = sorted(set(written) & set(located.unkeyed))
        if shared:
            raise SharedContainerRequired(shared[0])
        restored = {path: (root / path).read_bytes() for path in written}
        restored.update(dict.fromkeys(_empty_folders_under(root), b""))
        return restored


def _unit_save_names(unit: bytes, scratch: Path) -> list[str]:
    """The save names on each volume a unit holds, which a merge claims for its game."""
    binding = _binding()
    try:
        unpacked = unpack_save_unit(
            unit, scratch, max_entry_bytes=MEMORY_CARD_MAX_BYTES
        )
    except UnsafeArchive as exc:
        raise SaveRestoreError(f"The save can't be unpacked: {exc}") from exc
    names: list[str] = []
    for volume in unpacked.names:
        try:
            listing = binding.list_card(scratch / volume)
        except binding.SigilError:
            continue
        names.extend(entry.name for entry in listing.entries)
    return names


def restore_layouts(platform: str) -> tuple[Any, ...]:
    """Sigil's layout rows for a sigil platform slug, the libretro default first.

    Raises:
        SaveRestoreError: the binding is absent.
    """
    return tuple(_binding().layouts(platform))


def _region_option(platform: str, core: str) -> str:
    """The option `core`'s layout picks a shared file by the disc's region, or ""."""
    try:
        rows = restore_layouts(platform)
    except _binding().SigilError:
        return ""
    return next((row.region_option for row in rows if row.id == core), "")


def _selecting_options(
    alternates: Iterable[Any], container_path: str, platform: str, core: str
) -> dict[str, str | None]:
    """The options that make the layout take the sent container, where known."""
    options: dict[str, str | None] = {}
    for alternate in alternates:
        if alternate.path == container_path:
            options.update(alternate.options)
    region = _region_option(platform, core)
    if region and region not in options:
        options[region] = None
    return options


def _refuse_without_own_saves(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion],
) -> None:
    """Refuse a unit that holds none of the game's saves.

    Raises:
        SigilRefusal: with `NOT_FOUND`.
    """
    try:
        _check_restore(unit, game, target, companions)
    except SigilRefusal as refusal:
        if refusal.code is RefusalCode.NOT_FOUND:
            raise


def _merge(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion],
    root: Path,
    scratch: Path,
) -> Any:
    """Merge the unit into the save root and return what sigil located there first.

    Raises:
        SigilRefusal: sigil refused the merge and wrote nothing.
    """
    binding = _binding()
    try:
        located = _locate(binding, game, target, root)
        if game.result.platform in VOLUME_PLATFORMS:
            seen = binding.collect(
                **_sync_kwargs(game, target, root),
                claimed=_unit_save_names(unit, scratch),
                companions=[
                    binding.SigilCompanion(game_ids=c.game_ids) for c in companions
                ],
            )
            _restore(
                unit,
                game,
                target,
                root,
                companions,
                state=seen.state,
                overwrite_local=True,
            )
        else:
            try:
                _restore(unit, game, target, root, companions, overwrite_local=True)
            except SigilRefusal as refusal:
                # A full card is refused before sigil says whose saves the unit holds.
                if refusal.code is RefusalCode.NO_SPACE:
                    _refuse_without_own_saves(unit, game, target, companions)
                raise
    except binding.SigilError as exc:
        raise _refusal(exc, game, target, companions) from exc
    return located


def _merge_into_container(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion],
    container_path: str,
    container: bytes,
) -> RestoredFiles:
    with tempfile.TemporaryDirectory(prefix="romm-restore-") as tmp:
        root = Path(tmp, "root")
        scratch = Path(tmp, "scratch")
        scratch.mkdir()
        sent = root / container_path
        if not sent.resolve().is_relative_to(root.resolve()):
            raise SaveRestoreError(f"{container_path} leaves the save root")
        sent.parent.mkdir(parents=True, exist_ok=True)
        sent.write_bytes(container)
        # Sigil writes only a file whose bytes change, and writing sets the mtime.
        os.utime(sent, ns=(0, 0))

        try:
            located = _merge(unit, game, target, companions, root, scratch)
        except SigilRefusal as refusal:
            option = refusal.problem if refusal.code is RefusalCode.INVALID_ARG else ""
            # Option values stay single path segments, as the endpoint requires.
            if not option or target.options.get(option) or "/" in container_path:
                raise
            # The missing option names the saves' file, which the client sent.
            target = replace(target, options={**target.options, option: container_path})
            located = _merge(unit, game, target, companions, root, scratch)

        written = tuple(
            path
            for path in _files_under(root)
            if path != container_path or (root / path).stat().st_mtime_ns != 0
        )
        moved = tuple(path for path in written if path != container_path)
        if moved or not sent.is_file():
            raise ContainerMismatch(
                container_path,
                moved,
                _selecting_options(
                    located.alternates,
                    container_path,
                    game.result.platform,
                    target.core,
                ),
            )
        return {container_path: sent.read_bytes()}


async def restore_per_game(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion] = (),
) -> RestoredFiles:
    """Restore a unit into an empty save root and return what lands there.

    Raises:
        SharedContainerRequired: the target is a card, volume or drive image
            every game shares.
        SigilRefusal: sigil refused the restore.
    """
    return await asyncio.to_thread(_restore_per_game, unit, game, target, companions)


def _check_restore(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    companions: Sequence[RestoreCompanion] = (),
) -> None:
    with tempfile.TemporaryDirectory(prefix="romm-restore-check-") as tmp:
        _restore(unit, game, target, Path(tmp), companions)


async def check_restore(unit: bytes, game: SigilGame, target: RestoreTarget) -> None:
    """Restore a unit into a scratch save root and discard what it wrote.

    Raises:
        SigilRefusal: sigil refused the restore.
    """
    await asyncio.to_thread(_check_restore, unit, game, target)


async def merge_into_container(
    unit: bytes,
    game: SigilGame,
    target: RestoreTarget,
    container_path: str,
    container: bytes,
    companions: Sequence[RestoreCompanion] = (),
) -> RestoredFiles:
    """Merge a unit into the client's own card, volume or drive image and return it rewritten.

    Args:
        container_path: where the container sits under the save root; the caller
            has checked it stays inside. When sigil refuses for a missing
            option, that option is set to this path and the merge retried.

    Raises:
        ContainerMismatch: the restore wrote anywhere but `container_path`.
        SigilRefusal: sigil refused the merge.
    """
    return await asyncio.to_thread(
        _merge_into_container,
        unit,
        game,
        target,
        companions,
        container_path,
        container,
    )
