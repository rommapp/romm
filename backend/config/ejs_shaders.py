"""Custom EmulatorJS shader presets read from the shaders folder next to config.yml."""

import base64
import os
import re
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Final, Literal, TypedDict

from logger.formatter import highlight as hl
from logger.logger import log

# Shaders bundled with EmulatorJS, keyed by lowercase name without ".glslp".
BUILTIN_EJS_SHADERS_CANONICAL: Final[dict[str, str]] = {
    "disabled": "disabled",
    "none": "disabled",
    "2xscalehq": "2xScaleHQ.glslp",
    "4xscalehq": "4xScaleHQ.glslp",
    "bicubic": "bicubic",
    "crt-aperture": "crt-aperture.glslp",
    "crt-beam": "crt-beam",
    "crt-caligari": "crt-caligari",
    "crt-easymode": "crt-easymode.glslp",
    "crt-geom": "crt-geom.glslp",
    "crt-lottes": "crt-lottes",
    "crt-mattias": "crt-mattias.glslp",
    "crt-yeetron": "crt-yeetron",
    "crt-zfast": "crt-zfast",
    "mix-frames": "mix-frames",
    "sabr": "sabr",
}

PRESET_EXTENSION: Final = ".glslp"
# The browser build of RetroArch only runs GLSL, and loads lookup textures as images.
TEXT_RESOURCE_EXTENSIONS: Final = frozenset({".glsl", PRESET_EXTENSION})
IMAGE_RESOURCE_EXTENSIONS: Final = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tga"})
MAX_SHADER_FILE_SIZE: Final = 512 * 1024
MAX_TOTAL_SHADERS_SIZE: Final = 5 * 1024 * 1024

_REFERENCE_LINE = re.compile(r'^(\s*#reference\s+)"?([^"]*?)"?\s*$')
_ASSIGNMENT_LINE = re.compile(r'^(\s*([A-Za-z0-9_]+)\s*=\s*)"?([^"]*?)"?\s*$')
_SHADER_PASS_KEY = re.compile(r"shader\d+")


class EjsShaderFile(TypedDict):
    type: Literal["text", "base64"]
    value: str


class EjsShaderResource(EjsShaderFile):
    name: str


class EjsShaderPreset(TypedDict):
    """A preset in the object form EmulatorJS writes to /shader/ when it is selected."""

    shader: EjsShaderFile
    resources: list[EjsShaderResource]


class _SkipPreset(Exception):
    pass


class _QuotaReached(Exception):
    pass


def resolve_ejs_shader(name: str, preset_names: Collection[str]) -> str | None:
    """Map a configured shader name to the key EmulatorJS knows it by.

    A custom preset wins over a built-in shader of the same name, and a custom
    preset can be named by its file name alone when no other preset shares it.

    Returns:
        The custom preset path or built-in key, or None when nothing matches.
    """
    if name in preset_names:
        return name
    builtin = BUILTIN_EJS_SHADERS_CANONICAL.get(name.lower().removesuffix(".glslp"))
    if builtin:
        return builtin
    matches = presets_named(name, preset_names)
    return matches[0] if len(matches) == 1 else None


def presets_named(name: str, preset_names: Collection[str]) -> list[str]:
    return [k for k in preset_names if k.endswith(f"/{name}")]


def ejs_shaders_signature(shaders_dir: Path) -> tuple[tuple[str, int, int], ...]:
    """Path, size and modification time of every file, to tell when a reload is due."""
    signature = []
    for path, resolved in _walk_shader_files(shaders_dir):
        try:
            stat = resolved.stat()
        except OSError:
            continue
        signature.append((path.as_posix(), stat.st_size, stat.st_mtime_ns))
    return tuple(signature)


def load_ejs_shader_presets(shaders_dir: Path) -> dict[str, EjsShaderPreset]:
    """Build one EmulatorJS preset for each .glslp file under shaders_dir.

    Returns:
        The presets keyed by their path relative to shaders_dir.
    """
    reader = _ShaderReader(shaders_dir)
    presets: dict[str, EjsShaderPreset] = {}
    for path, resolved in _walk_shader_files(shaders_dir):
        if resolved.suffix.lower() != PRESET_EXTENSION:
            continue

        key = path.relative_to(shaders_dir).as_posix()
        try:
            presets[key] = _build_preset(path, reader)
        except _SkipPreset as exc:
            log.warning(f"Skipping shader preset {hl(key)}: {exc}")
        except _QuotaReached:
            log.warning(
                "Stopping shader loading: the custom shaders together exceed "
                f"the {MAX_TOTAL_SHADERS_SIZE} byte limit"
            )
            break

    return presets


class _ShaderReader:
    """Reads files inside the shaders folder once each, under the size limits."""

    def __init__(self, shaders_dir: Path) -> None:
        self.shaders_dir = shaders_dir
        self.total_size = 0
        self._cache: dict[Path, bytes] = {}

    def read(self, path: Path) -> bytes:
        resolved = path.resolve()
        if resolved in self._cache:
            return self._cache[resolved]
        if not resolved.is_relative_to(self.shaders_dir) or not resolved.is_file():
            raise _SkipPreset(f"{path.name} is missing or outside the shaders folder")

        try:
            size = resolved.stat().st_size
            if size > MAX_SHADER_FILE_SIZE:
                raise _SkipPreset(
                    f"{path.name} is {size} bytes, over the "
                    f"{MAX_SHADER_FILE_SIZE} byte limit per file"
                )
            if self.total_size + size > MAX_TOTAL_SHADERS_SIZE:
                raise _QuotaReached
            data = resolved.read_bytes()
        except OSError as exc:
            raise _SkipPreset(f"failed to read {path.name}: {exc}") from exc

        self.total_size += size
        self._cache[resolved] = data
        return data


def _build_preset(preset: Path, reader: _ShaderReader) -> EjsShaderPreset:
    resources: list[EjsShaderResource] = []
    names: dict[Path, str] = {}

    def add_resource(path: Path) -> str:
        resolved = path.resolve()
        if resolved in names:
            return names[resolved]

        extension = resolved.suffix.lower()
        if extension not in TEXT_RESOURCE_EXTENSIONS | IMAGE_RESOURCE_EXTENSIONS:
            raise _SkipPreset(f"{path.name} is not a GLSL shader or an image")

        # EmulatorJS writes resources into /shader/ without creating folders.
        name = f"r{len(names)}-{resolved.name}"
        names[resolved] = name
        data = reader.read(path)
        if extension == PRESET_EXTENSION:
            text = _rewrite_references(_decode(data), path.parent, add_resource)
            resources.append({"name": name, "type": "text", "value": text})
        elif extension in TEXT_RESOURCE_EXTENSIONS:
            resources.append({"name": name, "type": "text", "value": _decode(data)})
        else:
            encoded = base64.b64encode(data).decode("ascii")
            resources.append({"name": name, "type": "base64", "value": encoded})
        return name

    text = _rewrite_references(
        _decode(reader.read(preset)), preset.parent, add_resource
    )
    return {"shader": {"type": "text", "value": text}, "resources": resources}


def _rewrite_references(
    text: str, base_dir: Path, add_resource: Callable[[Path], str]
) -> str:
    """Point a preset's pass, texture and #reference paths at their resource names.

    EmulatorJS writes the selected preset to /shader/shader.glslp, so paths relative
    to the preset's own folder would otherwise resolve from /shader/.
    """
    lines = text.splitlines()
    textures: set[str] = set()
    for line in lines:
        match = _ASSIGNMENT_LINE.match(line)
        if match and match[2] == "textures":
            textures = {t.strip() for t in match[3].split(";") if t.strip()}

    def resource_name(raw_path: str) -> str:
        return add_resource(base_dir / raw_path.strip().replace("\\", "/"))

    rewritten = []
    for line in lines:
        if match := _REFERENCE_LINE.match(line):
            line = f'{match[1]}"{resource_name(match[2])}"'
        elif (match := _ASSIGNMENT_LINE.match(line)) and (
            _SHADER_PASS_KEY.fullmatch(match[2]) or match[2] in textures
        ):
            line = f'{match[1]}"{resource_name(match[3])}"'
        rewritten.append(line)
    return "\n".join(rewritten) + "\n"


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _walk_shader_files(shaders_dir: Path) -> Iterator[tuple[Path, Path]]:
    """Yield (traversal path, resolved path) for each file inside shaders_dir, in order."""
    if not shaders_dir.is_dir():
        return

    for root, dirs, files in os.walk(shaders_dir, followlinks=True):
        root_path = Path(root)
        resolved_root = root_path.resolve()
        # Follow symlinked dirs (aliases are kept) but prune any that loop back.
        ancestors = {
            resolved_root,
            *resolved_root.parents,
            *(p.resolve() for p in root_path.parents),
        }
        dirs[:] = [
            d
            for d in sorted(dirs)
            if not d.startswith(".")
            and (resolved_dir := (root_path / d).resolve()).is_relative_to(shaders_dir)
            and resolved_dir not in ancestors
        ]

        for file in sorted(files):
            if file.startswith("."):
                continue

            traversal_path = root_path / file
            resolved_file = traversal_path.resolve()
            if not resolved_file.is_relative_to(shaders_dir):
                log.debug(
                    f"Skipping a shader file outside the shaders directory: {hl(str(resolved_file))}"
                )
                continue

            if resolved_file.is_file():
                yield traversal_path, resolved_file
