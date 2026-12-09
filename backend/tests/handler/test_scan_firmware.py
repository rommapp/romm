from unittest.mock import patch

import pytest

from config.config_manager import Config
from handler.scan_handler import scan_firmware
from models.platform import Platform


@pytest.mark.parametrize("fs_slug", ["ps2-cds", "ps2-dvds"])
async def test_a_bound_platform_records_firmware_from_its_slug_folder(
    fs_slug: str,
) -> None:
    platform = Platform(name="Nintendo 64", slug="n64", fs_slug=fs_slug)
    platform.id = 1
    config = Config(STRUCTURE_TEMPLATES={"firmware": "{platform}/bios"})

    with patch(
        "handler.filesystem.firmware_handler.cm.get_config", return_value=config
    ):
        firmware = await scan_firmware(platform=platform, file_name="bios1.bin")

    assert firmware.file_path == "n64/bios"
    assert firmware.full_path == "n64/bios/bios1.bin"
    assert firmware.platform_id == 1
    assert firmware.md5_hash
