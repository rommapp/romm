#!/usr/bin/env python3
"""Build the netplay cores to WebAssembly from the pinned sources in cores.json."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "cores.json").read_text())
BUILDS_FILE = HERE / "builds.json"

LINK_FLAGS = [
    "-O3",
    "-sMODULARIZE=1",
    "-sEXPORT_ES6=1",
    "-sENVIRONMENT=web,worker,node",
    "-sALLOW_MEMORY_GROWTH=1",
    "-sEXPORTED_FUNCTIONS=_malloc,_free,_emscripten_stack_get_end,_emscripten_stack_get_current",
    "-sEXPORTED_RUNTIME_METHODS=HEAPU8,HEAP16,stringToNewUTF8",
    # Emscripten's 64 KiB default is less than RetroArch gives these cores.
    "-sSTACK_SIZE=1048576",
    "-Wl,--wrap=time,--wrap=gettimeofday,--wrap=clock_gettime",
    "-Wl,--wrap=localtime,--wrap=localtime_r,--wrap=mktime",
]

# RetroArch normally supplies these to a statically linked core.
COMMON_SOURCES = [
    "compat/compat_strl.c",
    "compat/compat_strcasestr.c",
    "compat/compat_posix_string.c",
    "compat/fopen_utf8.c",
    "encodings/encoding_crc32.c",
    "encodings/encoding_deflate.c",
    "encodings/encoding_utf.c",
    "file/file_path.c",
    "file/file_path_io.c",
    "streams/file_stream.c",
    "streams/file_stream_transforms.c",
    "streams/memory_stream.c",
    "string/rstrtod.c",
    "string/stdstring.c",
    "time/rtime.c",
    "vfs/vfs_implementation.c",
]


# Compilers write this date into cores that show when they were built.
os.environ["SOURCE_DATE_EPOCH"] = "946684800"


def run(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(args, cwd=cwd, check=True)  # nosec B603


def fetch(core: dict, source: Path) -> None:
    """Check out exactly the pinned commit, with the core's patch applied."""
    if not (source / ".git").exists():
        source.mkdir(parents=True, exist_ok=True)
        run("git", "init", "-q", cwd=source)
        run("git", "remote", "add", "origin", core["repo"], cwd=source)
    run("git", "fetch", "-q", "--depth", "1", "origin", core["commit"], cwd=source)
    run("git", "checkout", "-q", "--force", core["commit"], cwd=source)
    # Files an earlier patch added are not part of the commit.
    run("git", "clean", "-q", "-fd", cwd=source)
    if "patch" in core:
        run("git", "apply", str(HERE / core["patch"]), cwd=source)


def check_emscripten() -> None:
    """Refuse any other compiler than the pinned one, whose output would differ."""
    version = subprocess.run(  # nosec B603 B607
        ["emcc", "-dumpversion"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if version != CONFIG["emsdk"]:
        raise SystemExit(f"cores.json pins emsdk {CONFIG['emsdk']}, found {version}")


def find_license(source: Path) -> Path:
    for path in sorted(source.iterdir()):
        if path.is_file() and path.name.lower().startswith(("copying", "licen")):
            return path
    raise SystemExit(f"{source.name} has no license file to ship with its build")


def compile_core(core: dict, source: Path, jobs: int) -> None:
    run(
        "emmake",
        "make",
        f"-j{jobs}",
        "-C",
        core.get("directory", "."),
        "-f",
        core["makefile"].format(here=HERE),
        "platform=emscripten",
        *(arg.format(here=HERE) for arg in core.get("make_args", [])),
        cwd=source,
    )


def build(name: str, work: Path, out: Path, jobs: int) -> str:
    """Build one core into `out`, returning the hash of its wasm."""
    core = CONFIG["cores"][name]
    source = work / name
    fetch(core, source)
    compile_core(core, source, jobs)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{name}.mjs"
    # The makefiles name an ar archive .bc, which emcc would read as bitcode.
    archive = work / f"{name}.a"
    shutil.copyfile(source / core["library"], archive)
    common = source / core.get("libretro_common", "libretro-common")
    # A core without libretro-common names the folder of its libretro.h instead.
    include = source / core.get("libretro_include", common / "include")
    run(
        "emcc",
        *LINK_FLAGS,
        *core.get("link_flags", []),
        f"-I{include}",
        f"-I{common / 'include'}",
        str(HERE / "shim" / "netcore.c"),
        str(HERE / "shim" / "fixed_time.c"),
        *(str(HERE / path) for path in core.get("shim", [])),
        *(str(common / path) for path in COMMON_SOURCES if (common / path).exists()),
        str(archive),
        f"-Wl,-Map={work / name}.map",
        "-o",
        str(target),
    )
    wasm = target.with_suffix(".wasm").read_bytes()
    # Peers compare this before they start: only identical builds stay in step.
    manifest = {
        "core": name,
        "repo": core["repo"],
        "commit": core["commit"],
        "emsdk": CONFIG["emsdk"],
        "options": core.get("options", {}),
        "build": hashlib.sha256(wasm).hexdigest(),
    }
    (out / f"{name}.json").write_text(json.dumps(manifest, indent=2) + "\n")
    shutil.copyfile(find_license(source), out / f"{name}.LICENSE.txt")
    return manifest["build"]


def verify(builds: dict[str, str]) -> None:
    """Fail unless every build is the one builds.json records."""
    pinned = json.loads(BUILDS_FILE.read_text())
    wrong = [
        f"{name}: built {digest}, builds.json has {pinned.get(name)}"
        for name, digest in builds.items()
        if pinned.get(name) != digest
    ]
    if wrong:
        raise SystemExit("\n".join(["Unexpected netplay core builds:", *wrong]))


def pin(builds: dict[str, str]) -> None:
    pinned = json.loads(BUILDS_FILE.read_text()) | builds
    kept = {name: pinned[name] for name in sorted(pinned) if name in CONFIG["cores"]}
    BUILDS_FILE.write_text(json.dumps(kept, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cores", nargs="*", default=list(CONFIG["cores"]))
    parser.add_argument("--work", type=Path, default=HERE / ".work")
    parser.add_argument("--out", type=Path, default=HERE / "dist")
    parser.add_argument("--jobs", type=int, default=os.cpu_count())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="fail unless builds.json has these hashes"
    )
    mode.add_argument(
        "--pin", action="store_true", help="record these hashes in builds.json"
    )
    args = parser.parse_args()
    check_emscripten()
    builds = {
        name: build(name, args.work.resolve(), args.out.resolve(), args.jobs)
        for name in args.cores
    }
    if args.check:
        verify(builds)
    if args.pin:
        pin(builds)


if __name__ == "__main__":
    main()
