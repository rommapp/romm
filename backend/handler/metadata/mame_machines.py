"""MAME's own description of each arcade set, behind the gallery's arcade filters.

`update_mame_listxml_task` fills the store from the `-listxml` dump MAME
publishes with every release. Until it has run, a set still gets the parent or
clone RomM's bundled MAME index knows.
"""

from pathlib import Path
from typing import Any, Final, NotRequired, TypedDict

from config import METADATA_DUMPS_PATH
from handler.dump_store import DumpStore
from handler.fixture_store import MAME_TABLE, fixture_get
from utils.arcade_platforms import MAME_SHORTNAME_PLATFORMS

MAME_MACHINES_TABLE: Final = "machines"
MAME_MACHINES_STORE: Final = DumpStore(
    Path(METADATA_DUMPS_PATH),
    "mame_listxml",
    "v1",
    (MAME_MACHINES_TABLE,),
    required_table=MAME_MACHINES_TABLE,
)

SET_TYPE_PARENT: Final = "Parent"
SET_TYPE_CLONE: Final = "Clone"
SET_TYPE_BIOS: Final = "BIOS"

# MAME's driver status, named as MAME's own UI names it.
DRIVER_STATUSES: Final = {
    "good": "Good",
    "imperfect": "Imperfect",
    "preliminary": "Preliminary",
}

DISPLAY_TYPES: Final = {
    "raster": "Raster",
    "vector": "Vector",
    "lcd": "LCD",
    "svg": "SVG",
}

ORIENTATION_HORIZONTAL: Final = "Horizontal"
ORIENTATION_VERTICAL: Final = "Vertical"

# The `<control type>` values of MAME's DTD.
CONTROL_TYPES: Final = {
    "joy": "Joystick",
    "doublejoy": "Double joystick",
    "triplejoy": "Triple joystick",
    "stick": "Analog stick",
    "paddle": "Paddle",
    "pedal": "Pedal",
    "lightgun": "Lightgun",
    "positional": "Positional",
    "dial": "Dial",
    "trackball": "Trackball",
    "mouse": "Mouse",
    "only_buttons": "Buttons only",
    "keypad": "Keypad",
    "keyboard": "Keyboard",
    "mahjong": "Mahjong",
    "hanafuda": "Hanafuda",
    "gambling": "Gambling",
}


class MameMachine(TypedDict):
    """What `roms.mame_metadata` holds; the keys a filter reads are the database's."""

    set_type: str
    parent: str | None
    source: NotRequired[str | None]
    status: NotRequired[str | None]
    mechanical: NotRequired[bool]
    orientation: NotRequired[str | None]
    display: NotRequired[str | None]
    controls: NotRequired[list[str]]
    player_count: NotRequired[str | None]
    description: NotRequired[str | None]
    year: NotRequired[str | None]
    manufacturer: NotRequired[str | None]


def _set_type(cloneof: str | None, is_bios: bool) -> str:
    if is_bios:
        return SET_TYPE_BIOS
    return SET_TYPE_CLONE if cloneof else SET_TYPE_PARENT


def parse_machine(elem: Any) -> tuple[str, MameMachine] | None:
    """A `<machine>` element of `mame -listxml`, as its set name and record.

    Devices are skipped: they are parts other sets pull in, never a game.
    """
    name = elem.get("name")
    if not name or elem.get("isdevice") == "yes":
        return None

    cloneof = elem.get("cloneof") or None

    display = elem.find("display")
    orientation = None
    display_type = None
    if display is not None:
        display_type = DISPLAY_TYPES.get(display.get("type", ""))
        rotate = display.get("rotate", "0")
        orientation = (
            ORIENTATION_VERTICAL if rotate in ("90", "270") else ORIENTATION_HORIZONTAL
        )

    controls: list[str] = []
    player_count = None
    machine_input = elem.find("input")
    if machine_input is not None:
        players = machine_input.get("players", "0")
        if players.isdigit() and int(players) > 0:
            player_count = players
        for control in machine_input.iter("control"):
            label = CONTROL_TYPES.get(control.get("type", ""))
            if label and label not in controls:
                controls.append(label)

    driver = elem.find("driver")
    status = (
        DRIVER_STATUSES.get(driver.get("status", "")) if driver is not None else None
    )

    return name, {
        "set_type": _set_type(cloneof, elem.get("isbios") == "yes"),
        "parent": cloneof,
        "source": elem.get("sourcefile") or None,
        "status": status,
        "mechanical": elem.get("ismechanical") == "yes",
        "orientation": orientation,
        "display": display_type,
        "controls": controls,
        "player_count": player_count,
        "description": elem.findtext("description"),
        "year": elem.findtext("year"),
        "manufacturer": elem.findtext("manufacturer"),
    }


def _bundled_machine(shortname: str) -> MameMachine | None:
    """What the MAME index RomM ships knows: only whether a set is a clone."""
    entry = fixture_get(MAME_TABLE, shortname)
    if not entry:
        return None

    cloneof = entry.get("cloneof") or None
    return {
        "set_type": _set_type(cloneof, is_bios=False),
        "parent": cloneof,
        "description": entry.get("description"),
        "year": entry.get("year"),
        "manufacturer": entry.get("manufacturer"),
    }


def mame_machine(platform_slug: str, fs_name: str) -> MameMachine | None:
    """MAME's record for a rom's set, or None off the MAME-named platforms."""
    if platform_slug not in MAME_SHORTNAME_PLATFORMS:
        return None

    # Set names are lowercase, and a set is a zip, a 7z or a folder.
    shortname = Path(fs_name).stem.lower()
    if MAME_MACHINES_STORE.exists():
        machine: MameMachine | None = MAME_MACHINES_STORE.get(
            MAME_MACHINES_TABLE, shortname
        )
        return machine

    return _bundled_machine(shortname)
