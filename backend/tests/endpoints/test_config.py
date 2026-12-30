import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import status

from config.config_manager import (
    DEFAULT_EXCLUDED_EXTENSIONS,
    DEFAULT_EXCLUDED_FILES,
    DEFAULT_EXCLUDED_MULTI_FILE_DIRS,
    DEFAULT_EXCLUDED_PLATFORM_DIRS,
    ConvertoConfig,
    ExclusionType,
)
from config.config_manager import config_manager as cm
from handler.metadata.hasheous_handler import HasheousHandler


def test_config(client):
    response = client.get("/api/config")
    assert response.status_code == status.HTTP_200_OK

    config = response.json()
    assert config.get("EXCLUDED_PLATFORMS") == sorted(DEFAULT_EXCLUDED_PLATFORM_DIRS)
    assert config.get("EXCLUDED_SINGLE_EXT") == sorted(
        e.lower() for e in DEFAULT_EXCLUDED_EXTENSIONS
    )
    assert config.get("EXCLUDED_SINGLE_FILES") == sorted(DEFAULT_EXCLUDED_FILES)
    assert config.get("EXCLUDED_MULTI_FILES") == sorted(
        DEFAULT_EXCLUDED_MULTI_FILE_DIRS
    )
    assert config.get("EXCLUDED_MULTI_PARTS_EXT") == sorted(
        e.lower() for e in DEFAULT_EXCLUDED_EXTENSIONS
    )
    assert config.get("EXCLUDED_MULTI_PARTS_FILES") == sorted(DEFAULT_EXCLUDED_FILES)
    assert config.get("DEFAULT_EXCLUDED_MULTI_FILE_DIRS") == list(
        DEFAULT_EXCLUDED_MULTI_FILE_DIRS
    )
    assert config.get("PLATFORMS_BINDING") == {}
    assert config.get("EJS_DEFAULT_CORES") == {}
    assert config.get("EJS_CACHE_ENABLED") is True
    assert not config.get("SKIP_HASH_CALCULATION")
    assert config.get("GAMELIST_MEDIA_THUMBNAIL") == "box2d"
    assert config.get("GAMELIST_MEDIA_IMAGE") == "screenshot"
    assert config.get("GAMELIST_MEDIA_OVERWRITE") is False
    assert config.get("GAMELIST_AUTO_EXPORT_ON_SCAN") is False
    assert config.get("PEGASUS_AUTO_EXPORT_ON_SCAN") is False


def test_config_parse_error_gated_by_auth(client, access_token: str):
    # The raw parser error can leak the config file path, so it is only
    # returned to authenticated users.
    cfg = cm.get_config()
    cfg.CONFIG_FILE_PARSE_ERROR = 'in "/data/config.yml", line 2'

    with patch.object(cm, "get_config", return_value=cfg):
        anon = client.get("/api/config")
        assert anon.status_code == status.HTTP_200_OK
        assert anon.json().get("CONFIG_FILE_PARSE_ERROR") is None

        auth = client.get(
            "/api/config",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert auth.status_code == status.HTTP_200_OK
        assert (
            auth.json().get("CONFIG_FILE_PARSE_ERROR")
            == 'in "/data/config.yml", line 2'
        )


def test_config_names_the_hasheous_server(client):
    with (
        patch(
            "handler.metadata.hasheous_handler.HASHEOUS_API_URL",
            "http://hasheous.lan:8080/api/v1",
        ),
        patch("endpoints.configs.meta_hasheous_handler", HasheousHandler()),
    ):
        response = client.get("/api/config")

    assert response.json()["HASHEOUS_URL"] == "http://hasheous.lan:8080"


SHADER_PRESET = {
    "shader": {"type": "text", "value": "shaders = 0\n"},
    "resources": [],
}


def test_config_resolves_shader_settings(client):
    cfg = cm.get_config()
    settings = {
        "snes": {"shader": "crt-geom", "vsync": "enabled"},
        "nes": {"shader": "custom.glslp"},
        "gba": {"shader": "missing.glslp"},
        "n64": {"vsync": "disabled"},
    }
    presets = {"crt/custom.glslp": SHADER_PRESET}

    with (
        patch.object(cfg, "EJS_SETTINGS", settings),
        patch.object(cm, "get_config", return_value=cfg),
        patch.object(cm, "get_ejs_shaders", return_value=presets),
    ):
        response = client.get("/api/config")

    assert response.json()["EJS_SETTINGS"] == {
        "snes": {"shader": "crt-geom.glslp", "vsync": "enabled"},
        "nes": {"shader": "crt/custom.glslp"},
        "gba": {"shader": "disabled"},
        "n64": {"vsync": "disabled"},
    }
    assert "EJS_SHADERS" not in response.json()
    assert settings["gba"]["shader"] == "missing.glslp"


def test_get_shaders(client, access_token: str):
    presets = {"crt/custom.glslp": SHADER_PRESET}
    with patch.object(cm, "get_ejs_shaders", return_value=presets):
        response = client.get(
            "/api/config/shaders",
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == presets


def test_get_shaders_requires_auth(client):
    response = client.get("/api/config/shaders")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_add_platform_binding_payload_shape(client, access_token: str):
    with patch.object(cm, "add_platform_binding") as add_platform_binding:
        response = client.post(
            "/api/config/system/platforms",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fs_slug": "n64", "slug": "nintendo-64"},
        )

    assert response.status_code == status.HTTP_200_OK
    add_platform_binding.assert_called_once_with("n64", "nintendo-64")


def test_add_platform_version_payload_shape(client, access_token: str):
    with patch.object(cm, "add_platform_version") as add_platform_version:
        response = client.post(
            "/api/config/system/versions",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fs_slug": "n64", "slug": "1.0"},
        )

    assert response.status_code == status.HTTP_200_OK
    add_platform_version.assert_called_once_with("n64", "1.0")


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/api/config/system/platforms", "add_platform_binding"),
        ("/api/config/system/versions", "add_platform_version"),
    ],
)
@pytest.mark.parametrize(
    "payload",
    [
        {"fs_slug": "gc", "slug": ""},
        {"fs_slug": "gc", "slug": "   "},
        {"fs_slug": "", "slug": "ngc"},
    ],
)
def test_empty_mapping_values_are_rejected(
    client, access_token: str, path: str, method: str, payload: dict[str, str]
):
    """config.yml refuses to load an empty value, so it must never be written."""
    with patch.object(cm, method) as add_mapping:
        response = client.post(
            path,
            headers={"Authorization": f"Bearer {access_token}"},
            json=payload,
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    add_mapping.assert_not_called()


def test_mapping_a_folder_with_a_case_variant_sibling_is_rejected(
    client, access_token: str
):
    """One config key covers both, so the write would remap the sibling too."""
    with (
        patch(
            "endpoints.configs.fs_platform_handler.find_ambiguous_folders",
            AsyncMock(return_value=["PSX", "psx"]),
        ),
        patch.object(cm, "add_platform_binding") as add_platform_binding,
    ):
        response = client.post(
            "/api/config/system/platforms",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fs_slug": "PSX", "slug": "ps2"},
        )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert "differ only by case" in response.json()["detail"]
    add_platform_binding.assert_not_called()


def test_mapping_a_folder_whose_name_is_unique_is_allowed(client, access_token: str):
    with (
        patch(
            "endpoints.configs.fs_platform_handler.find_ambiguous_folders",
            AsyncMock(return_value=[]),
        ),
        patch.object(cm, "add_platform_binding") as add_platform_binding,
    ):
        response = client.post(
            "/api/config/system/platforms",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fs_slug": "Nintendo 64", "slug": "n64"},
        )

    assert response.status_code == status.HTTP_200_OK
    add_platform_binding.assert_called_once_with("Nintendo 64", "n64")


def test_add_exclusion_payload_shape(client, access_token: str):
    with patch.object(cm, "add_exclusion") as add_exclusion:
        response = client.post(
            "/api/config/exclude",
            headers={"Authorization": f"Bearer {access_token}"},
            json={
                "exclusion_type": "EXCLUDED_SINGLE_FILES",
                "exclusion_value": "README.txt",
            },
        )

    assert response.status_code == status.HTTP_200_OK
    add_exclusion.assert_called_once_with(
        ExclusionType.EXCLUDED_SINGLE_FILES, "README.txt"
    )


def test_add_exclusion_rejects_unknown_type(client, access_token: str):
    """An unknown type used to reach `Config.__getattribute__` and 500."""
    with patch.object(cm, "add_exclusion") as add_exclusion:
        response = client.post(
            "/api/config/exclude",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"exclusion_type": "platforms", "exclusion_value": "README.txt"},
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    add_exclusion.assert_not_called()


def test_delete_exclusion_rejects_unknown_type(client, access_token: str):
    with patch.object(cm, "remove_exclusion") as remove_exclusion:
        response = client.delete(
            "/api/config/exclude/platforms/README.txt",
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    remove_exclusion.assert_not_called()


def _scan_payload(**overrides):
    payload = {
        "metadata_priority": ["igdb", "moby"],
        "artwork_priority": ["sgdb", "igdb"],
        "cover_priority": ["igdb", "ss"],
        "screenshot_priority": None,
        "manual_priority": None,
        "region_priority": ["us", "eu"],
        "language_priority": ["en", "fr"],
        "media": ["box2d", "screenshot"],
        "gamelist_export": True,
        "gamelist_thumbnail": "box2d",
        "gamelist_image": "screenshot",
        "gamelist_overwrite": True,
        "pegasus_export": False,
    }
    payload.update(overrides)
    return payload


def test_update_scan_settings_payload_shape(client, access_token: str):
    with patch.object(cm, "update_scan_settings") as update_scan_settings:
        response = client.put(
            "/api/config/scan",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_scan_payload(),
        )

    assert response.status_code == status.HTTP_200_OK
    update_scan_settings.assert_called_once_with(
        metadata_priority=["igdb", "moby"],
        artwork_priority=["sgdb", "igdb"],
        artwork_overrides={
            "cover": ["igdb", "ss"],
            "screenshot": None,
            "manual": None,
        },
        region_priority=["us", "eu"],
        language_priority=["en", "fr"],
        media=["box2d", "screenshot"],
        gamelist_export=True,
        gamelist_thumbnail="box2d",
        gamelist_image="screenshot",
        gamelist_overwrite=True,
        pegasus_export=False,
    )


def test_update_scan_settings_requires_auth(client):
    response = client.put("/api/config/scan", json=_scan_payload())
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_update_scan_settings_rejects_unknown_source(client, access_token: str):
    with patch.object(cm, "update_scan_settings") as update_scan_settings:
        response = client.put(
            "/api/config/scan",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_scan_payload(metadata_priority=["igdb", "not-a-source"]),
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    update_scan_settings.assert_not_called()


def test_update_scan_settings_rejects_invalid_gamelist_thumbnail(
    client, access_token: str
):
    # `screenshot` is a valid media type but not a valid gamelist thumbnail.
    with patch.object(cm, "update_scan_settings") as update_scan_settings:
        response = client.put(
            "/api/config/scan",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_scan_payload(gamelist_thumbnail="screenshot"),
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    update_scan_settings.assert_not_called()


def test_update_scan_settings_normalizes_codes(client, access_token: str):
    with patch.object(cm, "update_scan_settings") as update_scan_settings:
        response = client.put(
            "/api/config/scan",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_scan_payload(
                region_priority=["US", " eu ", "us", ""],
                language_priority=["EN", "en"],
            ),
        )

    assert response.status_code == status.HTTP_200_OK
    _, kwargs = update_scan_settings.call_args
    assert kwargs["region_priority"] == ["us", "eu"]
    assert kwargs["language_priority"] == ["en"]


def _converto_payload(**overrides):
    payload = {
        "download_conversion_enabled": True,
        "cache_max_size_gb": 20,
        "platform_formats": {"psp": "cso"},
    }
    payload.update(overrides)
    return payload


def test_update_converto_settings_normalizes_formats_and_keeps_the_ttl(
    client, access_token: str
):
    current = SimpleNamespace(
        CONVERTO=ConvertoConfig(cache_ttl_hours=72, scan_metadata=False)
    )
    with (
        patch.object(cm, "get_config", return_value=current),
        patch.object(cm, "update_converto_settings") as update_converto_settings,
    ):
        response = client.put(
            "/api/config/converto_settings",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_converto_payload(platform_formats={" PSP ": "CSO"}),
        )

    assert response.status_code == status.HTTP_200_OK
    update_converto_settings.assert_called_once_with(
        ConvertoConfig(
            download_conversion_enabled=True,
            scan_metadata=False,
            cache_ttl_hours=72,
            cache_max_size_gb=20,
            platform_formats={"psp": "cso"},
        )
    )


def test_update_converto_settings_requires_auth(client):
    response = client.put("/api/config/converto_settings", json=_converto_payload())
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize(
    "overrides",
    [
        {"platform_formats": {"psp": "rvz"}},
        {"platform_formats": {"psvita": "iso"}},
        {"platform_formats": {"xbox": "xiso"}},
        {"cache_max_size_gb": -1},
    ],
)
def test_update_converto_settings_rejects_invalid_values(
    client, access_token: str, overrides
):
    with patch.object(cm, "update_converto_settings") as update_converto_settings:
        response = client.put(
            "/api/config/converto_settings",
            headers={"Authorization": f"Bearer {access_token}"},
            json=_converto_payload(**overrides),
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    update_converto_settings.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        (
            "add_exclusion",
            "/api/config/exclude",
            {"exclusion_type": "EXCLUDED_MULTI_FILES", "exclusion_value": "%s"},
        ),
        (
            "add_platform_binding",
            "/api/config/system/platforms",
            {"fs_slug": "gc", "slug": "%s"},
        ),
        (
            "add_platform_binding",
            "/api/config/system/platforms",
            {"fs_slug": "%s", "slug": "ngc"},
        ),
        (
            "add_platform_version",
            "/api/config/system/versions",
            {"fs_slug": "%s", "slug": "ngc"},
        ),
        (
            "update_scan_settings",
            "/api/config/scan",
            {**_scan_payload(), "region_priority": ["us", "%s"]},
        ),
        (
            "update_scan_settings",
            "/api/config/scan",
            {**_scan_payload(), "language_priority": ["%s"]},
        ),
    ],
)
@pytest.mark.parametrize("text", ["\\ud800", "a\\u0000b", "a\\nb"])
def test_text_no_response_can_hold_is_never_written(
    client,
    access_token: str,
    method: str,
    path: str,
    payload: dict[str, Any],
    text: str,
):
    with patch.object(cm, method) as write:
        response = client.request(
            "PUT" if method == "update_scan_settings" else "POST",
            path,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            content=json.dumps(payload).replace("%s", text),
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    write.assert_not_called()


@pytest.mark.parametrize("fs_slug", ["./gba", "gba/", "..", "."])
def test_a_mapping_is_for_one_folder(client, access_token: str, fs_slug: str):
    with patch.object(cm, "add_platform_binding") as add_platform_binding:
        response = client.post(
            "/api/config/system/platforms",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fs_slug": fs_slug, "slug": "gba"},
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    add_platform_binding.assert_not_called()
