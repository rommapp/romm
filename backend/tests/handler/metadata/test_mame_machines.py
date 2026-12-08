from io import BytesIO
from pathlib import Path

import pytest
from defusedxml import ElementTree as ET

from handler.dump_store import DumpStore
from handler.filesystem.roms_handler import build_empty_fs_rom
from handler.metadata import mame_machines
from handler.metadata.mame_machines import (
    MAME_MACHINES_TABLE,
    MameMachine,
    mame_machine,
    parse_machine,
)
from handler.scan.merge import seed_rom_attrs
from handler.scan.sources import ScanType
from models.platform import Platform
from models.rom import Rom
from tasks.scheduled.update_mame_listxml import (
    import_listxml,
    update_mame_listxml_task,
)

# Trimmed from `mame -listxml`, DOCTYPE included, as the release ships it.
LISTXML = b"""<?xml version="1.0"?>
<!DOCTYPE mame [
<!ELEMENT mame (machine+)>
<!ATTLIST mame build CDATA #IMPLIED>
]>
<mame build="0.289">
  <machine name="sf2" sourcefile="capcom/cps1.cpp">
    <description>Street Fighter II: The World Warrior (World 910522)</description>
    <year>1991</year>
    <manufacturer>Capcom</manufacturer>
    <rom name="sf2e_30g.11e" size="131072"/>
    <display tag="screen" type="raster" rotate="0" width="384" height="224"/>
    <input players="2" coins="2">
      <control type="joy" player="1" buttons="6" ways="8"/>
      <control type="joy" player="2" buttons="6" ways="8"/>
    </input>
    <driver status="good" emulation="good" savestate="supported"/>
  </machine>
  <machine name="sf2ce" sourcefile="capcom/cps1.cpp" cloneof="sf2" romof="sf2">
    <description>Street Fighter II': Champion Edition (World 920513)</description>
    <year>1992</year>
    <manufacturer>Capcom</manufacturer>
    <display tag="screen" type="raster" rotate="0"/>
    <input players="2" coins="2"><control type="joy" player="1"/></input>
    <driver status="good"/>
  </machine>
  <machine name="centiped" sourcefile="atari/centiped.cpp">
    <description>Centipede (revision 4)</description>
    <display tag="screen" type="raster" rotate="270"/>
    <input players="2"><control type="trackball" player="1"/><control type="only_buttons"/></input>
    <driver status="imperfect"/>
  </machine>
  <machine name="neogeo" sourcefile="neogeo/neogeo.cpp" isbios="yes">
    <description>Neo-Geo MV-6F</description>
    <driver status="good"/>
  </machine>
  <machine name="taf_l7" sourcefile="pinball/williams.cpp" ismechanical="yes">
    <description>The Addams Family (L-7)</description>
    <input players="4"><control type="only_buttons"/></input>
    <driver status="preliminary"/>
  </machine>
  <machine name="z80" sourcefile="devices/cpu/z80/z80.cpp" isdevice="yes" runnable="no">
    <description>Zilog Z80</description>
  </machine>
</mame>
"""


def _machines() -> dict[str, MameMachine]:
    root = ET.fromstring(LISTXML)
    parsed = (parse_machine(elem) for elem in root.iter("machine"))
    return {name: machine for name, machine in filter(None, parsed)}


class TestParseMachine:
    def test_a_parent_set(self):
        sf2 = _machines()["sf2"]

        assert sf2["set_type"] == "Parent"
        assert sf2["parent"] is None
        assert sf2["source"] == "capcom/cps1.cpp"
        assert sf2["status"] == "Good"
        assert sf2["orientation"] == "Horizontal"
        assert sf2["display"] == "Raster"
        assert sf2["controls"] == ["Joystick"]
        assert sf2["player_count"] == "2"
        assert sf2["mechanical"] is False
        assert sf2["year"] == "1991"
        assert sf2["manufacturer"] == "Capcom"

    def test_a_clone(self):
        sf2ce = _machines()["sf2ce"]

        assert sf2ce["set_type"] == "Clone"
        assert sf2ce["parent"] == "sf2"

    def test_a_rotated_screen_is_vertical(self):
        centiped = _machines()["centiped"]

        assert centiped["orientation"] == "Vertical"
        assert centiped["status"] == "Imperfect"
        assert centiped["controls"] == ["Trackball", "Buttons only"]

    def test_a_bios_set(self):
        neogeo = _machines()["neogeo"]

        assert neogeo["set_type"] == "BIOS"
        assert neogeo["display"] is None
        assert neogeo["player_count"] is None

    def test_a_mechanical_machine(self):
        pinball = _machines()["taf_l7"]

        assert pinball["mechanical"] is True
        assert pinball["status"] == "Preliminary"
        assert pinball["player_count"] == "4"

    def test_devices_are_skipped(self):
        assert "z80" not in _machines()


@pytest.fixture
def machines_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DumpStore:
    store = DumpStore(
        tmp_path,
        "mame_listxml",
        "test",
        (MAME_MACHINES_TABLE,),
        required_table=MAME_MACHINES_TABLE,
    )
    monkeypatch.setattr(mame_machines, "MAME_MACHINES_STORE", store)
    return store


class TestImportListxml:
    def test_writes_every_set_but_the_devices(self, machines_store: DumpStore):
        with machines_store.build() as writer:
            written = import_listxml(BytesIO(LISTXML), writer)

        assert written == 5
        assert machines_store.get(MAME_MACHINES_TABLE, "sf2ce")["parent"] == "sf2"
        assert machines_store.get(MAME_MACHINES_TABLE, "z80") is None

    def test_the_download_follows_the_release_redirect(self):
        # GitHub serves release assets through a redirect to its CDN.
        assert update_mame_listxml_task.follow_redirects is True


class TestMameMachine:
    def test_off_the_arcade_platforms(self):
        assert mame_machine("snes", "sf2ce.zip") is None

    def test_reads_the_downloaded_list(self, machines_store: DumpStore):
        with machines_store.build() as writer:
            import_listxml(BytesIO(LISTXML), writer)

        machine = mame_machine("arcade", "SF2CE.zip")

        assert machine is not None
        assert machine["source"] == "capcom/cps1.cpp"
        assert mame_machine("arcade", "unknown.zip") is None

    def test_a_scan_seeds_the_record(self, machines_store: DumpStore):
        platform = Platform(id=1, slug="arcade", fs_slug="arcade", name="Arcade")
        rom = Rom(id=1, fs_path="arcade/roms")
        fs_rom = build_empty_fs_rom("100lionsa.zip", "arcade/roms", flat=True)

        attrs = seed_rom_attrs(ScanType.QUICK, platform, rom, fs_rom, newly_added=True)

        assert attrs["mame_metadata"]["parent"] == "100lions"

    def test_falls_back_to_the_bundled_index(self, machines_store: DumpStore):
        assert not machines_store.exists()

        machine = mame_machine("arcade", "100lionsa.zip")

        assert machine is not None
        assert machine["set_type"] == "Clone"
        assert machine["parent"] == "100lions"
        assert "source" not in machine
