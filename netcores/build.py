#!/usr/bin/env python3
"""Build the netplay cores to WebAssembly from the pinned sources in cores.json."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "cores.json").read_text())

LINK_FLAGS = [
    "-O3",
    "-sMODULARIZE=1",
    "-sEXPORT_ES6=1",
    "-sENVIRONMENT=web,worker,node",
    "-sALLOW_MEMORY_GROWTH=1",
    "-sEXPORTED_FUNCTIONS=_malloc,_free",
    "-sEXPORTED_RUNTIME_METHODS=HEAPU8,HEAP16,stringToNewUTF8",
    "-Wl,--wrap=time,--wrap=gettimeofday,--wrap=clock_gettime",
]

# RetroArch normally supplies these to a statically linked core.
COMMON_SOURCES = [
    "compat/compat_strl.c",
    "compat/compat_strcasestr.c",
    "compat/compat_posix_string.c",
    "compat/fopen_utf8.c",
    "encodings/encoding_crc32.c",
    "encodings/encoding_utf.c",
    "file/file_path.c",
    "file/file_path_io.c",
    "streams/file_stream.c",
    "streams/file_stream_transforms.c",
    "streams/memory_stream.c",
    "string/stdstring.c",
    "time/rtime.c",
    "vfs/vfs_implementation.c",
]


def run(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def fetch(name: str, core: dict, source: Path) -> None:
    """Check out exactly the pinned commit and apply netcores/patches/<core>."""
    if not (source / ".git").exists():
        source.mkdir(parents=True, exist_ok=True)
        run("git", "init", "-q", cwd=source)
        run("git", "remote", "add", "origin", core["repo"], cwd=source)
    run("git", "fetch", "-q", "--depth", "1", "origin", core["commit"], cwd=source)
    run("git", "checkout", "-q", "--force", core["commit"], cwd=source)
    # Files an earlier patch added are not part of the commit.
    run("git", "clean", "-q", "-fd", cwd=source)
    for patch in sorted((HERE / "patches" / name).glob("*.patch")):
        run("git", "apply", "--whitespace=nowarn", str(patch), cwd=source)


def build(name: str, work: Path, out: Path, jobs: int) -> None:
    core = CONFIG["cores"][name]
    source = work / name
    fetch(name, core, source)
    run(
        "emmake",
        "make",
        f"-j{jobs}",
        "-f",
        core["makefile"],
        "platform=emscripten",
        *core.get("make_args", []),
        cwd=source,
    )
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{name}.mjs"
    # The makefiles name an ar archive .bc, which emcc would read as bitcode.
    archive = work / f"{name}.a"
    shutil.copyfile(source / core["library"], archive)
    common = source / core["libretro_common"]
    run(
        "emcc",
        *LINK_FLAGS,
        *core.get("link_flags", []),
        f"-I{common / 'include'}",
        str(HERE / "shim" / "netcore.c"),
        str(HERE / "shim" / "fixed_time.c"),
        *(str(HERE / path) for path in core.get("shim", [])),
        *(str(common / path) for path in COMMON_SOURCES if (common / path).exists()),
        str(archive),
        "-o",
        str(target),
    )
    wasm = target.with_suffix(".wasm").read_bytes()
    # Peers compare this before they start: only identical builds stay in step.
    manifest = {"core": name, "commit": core["commit"], "emsdk": CONFIG["emsdk"]}
    manifest["build"] = hashlib.sha256(wasm).hexdigest()
    (out / f"{name}.json").write_text(json.dumps(manifest, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cores", nargs="*", default=list(CONFIG["cores"]))
    parser.add_argument("--work", type=Path, default=HERE / ".work")
    parser.add_argument("--out", type=Path, default=HERE / "dist")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    args = parser.parse_args()
    for name in args.cores:
        build(name, args.work.resolve(), args.out.resolve(), args.jobs)


if __name__ == "__main__":
    main()
