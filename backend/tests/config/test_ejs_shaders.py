import base64

import pytest

from config.config_manager import ConfigManager
from config.ejs_shaders import (
    MAX_SHADER_FILE_SIZE,
    load_ejs_shader_presets,
    resolve_ejs_shader,
)


@pytest.fixture
def shaders_dir(tmp_path):
    path = tmp_path / "shaders"
    path.mkdir()
    return path


def resources(preset):
    return {r["name"]: (r["type"], r["value"]) for r in preset["resources"]}


def test_missing_dir_has_no_presets(tmp_path):
    assert load_ejs_shader_presets(tmp_path / "shaders") == {}


def test_preset_paths_point_at_flat_resource_names(shaders_dir):
    crt = shaders_dir / "crt"
    (crt / "shaders").mkdir(parents=True)
    (crt / "shaders" / "crt-geom.glsl").write_text("void main() {}")
    (crt / "lut.png").write_bytes(b"\x89PNG\r\n")
    (crt / "crt-geom.glslp").write_text(
        "shaders = 1\n"
        'shader0 = "shaders/crt-geom.glsl"\n'
        "filter_linear0 = false\n"
        'textures = "LUT"\n'
        "LUT = lut.png\n"
        "LUT_linear = true\n"
    )

    presets = load_ejs_shader_presets(shaders_dir)

    assert list(presets) == ["crt/crt-geom.glslp"]
    preset = presets["crt/crt-geom.glslp"]
    assert preset["shader"] == {
        "type": "text",
        "value": "shaders = 1\n"
        'shader0 = "r0-crt-geom.glsl"\n'
        "filter_linear0 = false\n"
        'textures = "LUT"\n'
        'LUT = "r1-lut.png"\n'
        "LUT_linear = true\n",
    }
    assert resources(preset) == {
        "r0-crt-geom.glsl": ("text", "void main() {}"),
        "r1-lut.png": ("base64", base64.b64encode(b"\x89PNG\r\n").decode()),
    }


def test_only_presets_become_entries(shaders_dir):
    (shaders_dir / "pass.glsl").write_text("void main() {}")
    (shaders_dir / "pass.slang").write_text("#version 450")
    (shaders_dir / "a.glslp").write_text("shaders = 1\nshader0 = pass.glsl\n")
    (shaders_dir / ".hidden.glslp").write_text("shaders = 0\n")

    assert list(load_ejs_shader_presets(shaders_dir)) == ["a.glslp"]


def test_parent_and_reference_paths_are_followed(shaders_dir):
    (shaders_dir / "common").mkdir()
    (shaders_dir / "common" / "pass.glsl").write_text("pass")
    (shaders_dir / "base.glslp").write_text("shaders = 1\nshader0 = common/pass.glsl\n")
    (shaders_dir / "variants").mkdir()
    (shaders_dir / "variants" / "v.glslp").write_text(
        '#reference "../base.glslp"\nshader0 = ../common/pass.glsl\n'
    )

    preset = load_ejs_shader_presets(shaders_dir)["variants/v.glslp"]

    assert preset["shader"]["value"] == (
        '#reference "r0-base.glslp"\nshader0 = "r1-pass.glsl"\n'
    )
    assert resources(preset) == {
        "r1-pass.glsl": ("text", "pass"),
        "r0-base.glslp": ("text", 'shaders = 1\nshader0 = "r1-pass.glsl"\n'),
    }


@pytest.mark.parametrize(
    "shader0",
    ["missing.glsl", "../outside.glsl", "pass.slang"],
    ids=["missing", "outside", "unsupported"],
)
def test_preset_with_unusable_reference_is_skipped(tmp_path, shaders_dir, shader0):
    (tmp_path / "outside.glsl").write_text("secret")
    (shaders_dir / "pass.slang").write_text("#version 450")
    (shaders_dir / "bad.glslp").write_text(f"shaders = 1\nshader0 = {shader0}\n")
    (shaders_dir / "good.glslp").write_text("shaders = 0\n")

    assert list(load_ejs_shader_presets(shaders_dir)) == ["good.glslp"]


def test_preset_with_oversized_file_is_skipped(shaders_dir):
    (shaders_dir / "big.glsl").write_text("x" * (MAX_SHADER_FILE_SIZE + 1))
    (shaders_dir / "big.glslp").write_text("shaders = 1\nshader0 = big.glsl\n")
    (shaders_dir / "small.glslp").write_text("shaders = 0\n")

    assert list(load_ejs_shader_presets(shaders_dir)) == ["small.glslp"]


def test_loading_stops_at_total_quota(shaders_dir):
    chunk = "x" * (500 * 1024)
    for i in range(12):
        (shaders_dir / f"p{i:02d}.glsl").write_text(chunk)
        (shaders_dir / f"p{i:02d}.glslp").write_text(f"shader0 = p{i:02d}.glsl\n")

    presets = load_ejs_shader_presets(shaders_dir)

    assert list(presets) == [f"p{i:02d}.glslp" for i in range(len(presets))]
    assert 0 < len(presets) < 12


def test_symlinks_outside_or_looping_are_skipped(tmp_path, shaders_dir):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "x.glslp").write_text("shaders = 0\n")
    (shaders_dir / "passes").mkdir()
    (shaders_dir / "passes" / "a.glslp").write_text("shaders = 0\n")
    try:
        (shaders_dir / "leak.glslp").symlink_to(tmp_path / "outside" / "x.glslp")
        (shaders_dir / "out").symlink_to(tmp_path / "outside", target_is_directory=True)
        (shaders_dir / "alias").symlink_to(
            shaders_dir / "passes", target_is_directory=True
        )
        (shaders_dir / "loop").symlink_to(shaders_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks not supported in environment")

    assert list(load_ejs_shader_presets(shaders_dir)) == [
        "alias/a.glslp",
        "passes/a.glslp",
    ]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("crt-geom", "crt-geom.glslp"),
        ("2xScaleHQ", "2xScaleHQ.glslp"),
        ("crt-beam.glslp", "crt-beam"),
        ("none", "disabled"),
        ("presets/custom.glslp", "presets/custom.glslp"),
        ("custom.glslp", "presets/custom.glslp"),
        ("shared.glslp", None),
        ("missing.glslp", None),
        ("sabr.glslp", "sabr.glslp"),
    ],
)
def test_resolve_ejs_shader(name, expected):
    presets = [
        "presets/custom.glslp",
        "a/shared.glslp",
        "b/shared.glslp",
        "sabr.glslp",
    ]
    assert resolve_ejs_shader(name, presets) == expected


def test_presets_reload_when_a_file_changes(tmp_path, shaders_dir):
    config_file = tmp_path / "config.yml"
    config_file.write_text("")
    preset = shaders_dir / "a.glslp"
    preset.write_text("shaders = 0\n")
    loader = ConfigManager(str(config_file))

    assert loader.get_ejs_shaders()["a.glslp"]["shader"]["value"] == "shaders = 0\n"

    preset.write_text("shaders = 1\nshader0 = b.glsl\n")
    (shaders_dir / "b.glsl").write_text("void main() {}")

    assert list(loader.get_ejs_shaders()) == ["a.glslp"]
    assert loader.get_ejs_shaders()["a.glslp"]["resources"][0]["name"] == "r0-b.glsl"


def test_unknown_and_ambiguous_shaders_warn_once(tmp_path, shaders_dir, mocker):
    (shaders_dir / "a").mkdir()
    (shaders_dir / "b").mkdir()
    (shaders_dir / "a" / "shared.glslp").write_text("shaders = 0\n")
    (shaders_dir / "b" / "shared.glslp").write_text("shaders = 0\n")
    config_file = tmp_path / "config.yml"
    config_file.write_text(
        "emulatorjs:\n  settings:\n"
        "    snes:\n      shader: shared.glslp\n"
        "    nes:\n      shader: missing.glslp\n"
    )
    loader = ConfigManager(str(config_file))
    warning = mocker.patch("config.config_manager.log.warning")

    loader.get_ejs_shaders()
    loader.get_ejs_shaders()

    messages = [str(call.args[0]) for call in warning.call_args_list]
    assert len(messages) == 2
    assert any("Ambiguous shader name 'shared.glslp'" in m for m in messages)
    assert any("Unknown shader 'missing.glslp'" in m for m in messages)
