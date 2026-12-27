"""The EmulatorJS cores the web player offers for each platform slug."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

EJS_CORES_BY_PLATFORM: Final[dict[str, list[str]]] = {
    "3do": ["opera"],
    "acpc": ["cap32", "crocods"],
    "amiga": ["puae"],
    "amiga-cd32": ["puae"],
    "arcade": [
        "mame2003_plus",
        "mame2003",
        "fbneo",
        "fbalpha2012_cps1",
        "fbalpha2012_cps2",
    ],
    "mame": ["mame2003_plus", "mame2003"],
    "fbneo": ["fbneo"],
    "fba": ["fbneo", "fbalpha2012_cps1", "fbalpha2012_cps2"],
    "neogeoaes": ["fbneo"],
    "neogeomvs": ["fbneo"],
    "atari2600": ["stella2014"],
    "atari-2600-plus": ["stella2014"],
    "atari5200": ["a5200"],
    "atari7800": ["prosystem"],
    "c-plus-4": ["vice_xplus4"],
    "c64": ["vice_x64sc", "vice_x64"],
    "cpet": ["vice_xpet"],
    "commodore-64c": ["vice_x64sc", "vice_x64"],
    "c128": ["vice_x128"],
    "commmodore-128": ["vice_x128"],
    "colecovision": ["gearcoleco"],
    "doom": ["prboom"],
    "dos": ["dosbox_pure"],
    "jaguar": ["virtualjaguar"],
    "lynx": ["handy"],
    "atari-lynx-mkii": ["handy"],
    "neo-geo-pocket": ["mednafen_ngp"],
    "neo-geo-pocket-color": ["mednafen_ngp"],
    "nes": ["fceumm", "nestopia"],
    "famicom": ["fceumm", "nestopia"],
    "fds": ["fceumm", "nestopia"],
    "game-televisison": ["fceumm"],
    "new-style-nes": ["fceumm"],
    "n64": ["mupen64plus_next", "parallel_n64"],
    "ique-player": ["mupen64plus_next"],
    "nds": ["melonds", "desmume", "desmume2015"],
    "nintendo-ds-lite": ["melonds", "desmume", "desmume2015"],
    "nintendo-dsi": ["melonds", "desmume", "desmume2015"],
    "nintendo-dsi-xl": ["melonds", "desmume", "desmume2015"],
    "gb": ["gambatte", "mgba"],
    "game-boy-pocket": ["gambatte", "mgba"],
    "game-boy-light": ["gambatte", "mgba"],
    "gba": ["mgba"],
    "game-boy-adavance-sp": ["mgba"],
    "game-boy-micro": ["mgba"],
    "gbc": ["gambatte", "mgba"],
    "pc-fx": ["mednafen_pcfx"],
    "psx": ["pcsx_rearmed", "mednafen_psx_hw"],
    "philips-cd-i": ["same_cdi"],
    "psp": ["ppsspp"],
    "segacd": ["genesis_plus_gx", "picodrive"],
    "sega32": ["picodrive"],
    "gamegear": ["genesis_plus_gx"],
    "sms": ["genesis_plus_gx"],
    "sega-mark-iii": ["genesis_plus_gx"],
    "sega-game-box-9": ["genesis_plus_gx"],
    "sega-master-system-ii": ["genesis_plus_gx", "smsplus"],
    "master-system-super-compact": ["genesis_plus_gx"],
    "master-system-girl": ["genesis_plus_gx"],
    "genesis": ["genesis_plus_gx"],
    "sega-mega-drive-2-slash-genesis": ["genesis_plus_gx"],
    "sega-mega-jet": ["genesis_plus_gx"],
    "mega-pc": ["genesis_plus_gx"],
    "tera-drive": ["genesis_plus_gx"],
    "sega-nomad": ["genesis_plus_gx"],
    "saturn": ["yabause"],
    "snes": ["snes9x"],
    "sfam": ["snes9x"],
    "super-nintendo-original-european-version": ["snes9x"],
    "super-famicom-shvc-001": ["snes9x"],
    "super-famicom-jr-model-shvc-101": ["snes9x"],
    "new-style-super-nes-model-sns-101": ["snes9x"],
    "tg16": ["mednafen_pce"],
    "turbografx-cd": ["mednafen_pce"],
    "supergrafx": ["mednafen_pce"],
    "vic-20": ["vice_xvic"],
    "virtualboy": ["beetle_vb"],
    "wonderswan": ["mednafen_wswan"],
    "swancrystal": ["mednafen_wswan"],
    "wonderswan-color": ["mednafen_wswan"],
    "zxs": ["fuse"],
}

# Entries the nightly EmulatorJS build adds or replaces, offered with netplay on.
# TODO: merge into EJS_CORES_BY_PLATFORM with the first EmulatorJS release after 4.2.3.
EJS_NIGHTLY_CORES_BY_PLATFORM: Final[dict[str, list[str]]] = {
    "3ds": ["azahar"],
    "new-nintendo-3ds": ["azahar"],
    "intellivision": ["freeintv"],
    "segacd": ["genesis_plus_gx", "genesis_plus_gx_wide", "picodrive"],
    "gamegear": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sms": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-mark-iii": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-game-box-9": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-master-system-ii": ["genesis_plus_gx", "genesis_plus_gx_wide", "smsplus"],
    "master-system-super-compact": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "master-system-girl": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "genesis": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-mega-drive-2-slash-genesis": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-mega-jet": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "mega-pc": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "tera-drive": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "sega-nomad": ["genesis_plus_gx", "genesis_plus_gx_wide"],
    "snes": ["snes9x", "bsnes"],
    "sfam": ["snes9x", "bsnes"],
    "super-nintendo-original-european-version": ["snes9x", "bsnes"],
    "super-famicom-shvc-001": ["snes9x", "bsnes"],
    "super-famicom-jr-model-shvc-101": ["snes9x", "bsnes"],
    "new-style-super-nes-model-sns-101": ["snes9x", "bsnes"],
}

# The netplay cores (netcores/) that stay in step when each player runs the game.
# The Famicom Disk System is left out: netplay cores load no BIOS.
ROLLBACK_CORES_BY_PLATFORM: Final[dict[str, list[str]]] = {
    "nes": ["fceumm"],
    "famicom": ["fceumm"],
    "game-televisison": ["fceumm"],
    "new-style-nes": ["fceumm"],
    "n64": ["mupen64plus_next"],
    "ique-player": ["mupen64plus_next"],
}

# The netplay cores that run both ends of a link cable, each with its own game.
# Two platforms can be linked when they share a core.
LINK_CORES_BY_PLATFORM: Final[dict[str, list[str]]] = {
    "gb": ["gambatte_link"],
    "game-boy-pocket": ["gambatte_link"],
    "game-boy-light": ["gambatte_link"],
    "gbc": ["gambatte_link"],
}

# Where the full image and a development checkout keep the built netplay cores.
NETCORE_PATHS: Final[tuple[Path, ...]] = (
    Path("/var/www/html/assets/netcores"),
    Path(__file__).resolve().parents[2] / "frontend" / "assets" / "netcores",
)


def installed_netcores(
    cores_by_platform: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """The platforms and cores of a netplay core map that this install ships a build of."""
    installed = {
        core
        for core in {core for cores in cores_by_platform.values() for core in cores}
        if any((path / f"{core}.json").is_file() for path in NETCORE_PATHS)
    }
    return {
        slug: available
        for slug, cores in cores_by_platform.items()
        if (available := [core for core in cores if core in installed])
    }
