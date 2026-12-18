from typing import Any

import pytest

from handler.sync.push_pull.config import validated_sync_config


def _config(**overrides: Any) -> dict[str, Any]:
    return {
        "ssh_host": "deck.local",
        "save_directories": [{"platform_slug": "gba", "path": "/saves/gba/"}],
    } | overrides


def test_fills_in_defaults_and_normalizes():
    config = validated_sync_config(
        _config(
            save_directories=[
                {"platform_slug": "gba", "path": "/saves/gba/", "extension": "SRM"}
            ]
        )
    )

    assert config == {
        "ssh_host": "deck.local",
        "ssh_port": 22,
        "ssh_username": "root",
        "save_directories": [
            {
                "platform_slug": "gba",
                "path": "/saves/gba",
                "unit": "file",
                "extension": ".srm",
            }
        ],
    }


@pytest.mark.parametrize(
    "sync_config, field",
    [
        (None, "ssh_host"),
        (_config(save_directories=[]), "save_directories"),
        (
            _config(save_directories=[{"platform_slug": "gba", "path": "saves"}]),
            "save_directories.0.path",
        ),
        (
            _config(
                save_directories=[
                    {"platform_slug": "gba", "path": "/saves", "unit": "disc"}
                ]
            ),
            "save_directories.0.unit",
        ),
        (_config(ssh_port=0), "ssh_port"),
        (_config(ssh_key_path="/etc/ssh/key"), "ssh_key_path"),
    ],
)
def test_names_the_invalid_field(sync_config: dict[str, Any] | None, field: str):
    with pytest.raises(ValueError, match=f"{field}:"):
        validated_sync_config(sync_config)
