# Netplay cores

Emulator cores built for netplay, without RetroArch, a clock or a main loop. JavaScript says when a frame runs and which buttons are held, so a session can rewind and replay frames. The session itself is in `frontend/src/islands/netplay/rollback/`.

- `cores.json` pins the commit of every core and the Emscripten version. Two players stay in step only on identical builds, so each build's hash is written beside it and compared before a game starts.
- `builds.json` holds the hash each build must have. The Docker image builds the cores that RomM offers and stops on any other hash, so run `build.py --pin` after changing a core, its flags or the shim.
- `shim/netcore.c` is the libretro frontend. Every core exports the same `nc_*` functions. `shim/gl.c` is linked only into cores that draw with WebGL 2.
- `patches/` holds the changes a core needs, mostly to save what its own state leaves out. A core names its patch in `cores.json`.
- `options` in `cores.json` are core settings, copied into the build's `.json`. Both players set the same ones with `nc_set_option` before `nc_load_game`.
- `homebrew/` holds the test games, all written for this project. No other game is ever committed or downloaded.

```bash
source /path/to/emsdk/emsdk_env.sh          # the version in cores.json
python3 netcores/build.py fceumm            # writes netcores/dist/
sh netcores/homebrew/build.sh               # its first lines name the compilers
node netcores/synctest.mjs fceumm netcores/dist/sofa-pong.nes
```

`synctest.mjs` guesses inputs wrong, rewinds the core and replays, then compares every state with a copy that never rewound. A core joins the netplay list only when it passes.

When a core fails, `leaks.mjs <core> <game> <map> [frames] [depth]` names the variables a load did not put back. The map is `<work>/<core>.map`, written by `build.py`. Caches and output buffers show up too, so check each name in the core's source.

| Core              | Systems tested                    | Frame / save / load (ms) | State  |
| ----------------- | --------------------------------- | ------------------------ | ------ |
| `fceumm`          | NES                               | 0.1 / 0.01 / 0.03        | 25 KB  |
| `snes9x`          | SNES, with SA-1, Super FX, DSP-1  | 1 to 2 / 0.2 / 0.2       | 824 KB |
| `genesis_plus_gx` | Genesis, Master System, Game Gear | 0.8 / 0.04 / 0.1         | 221 KB |
| `mednafen_pce`    | PC Engine cards                   | 0.25 / 0.02 / 0.03       | 91 KB  |

## Licenses

Each core keeps its own license, copied beside its build as `<core>.LICENSE.txt`. The licenses of `snes9x` and `genesis_plus_gx` forbid commercial use, and Genesis Plus GX also asks for its complete source: the commit in `cores.json` plus our patch in `patches/`.

## Game Boy link cable

`gambatte_link` is two Game Boys in one core. Each player runs both, joined in memory, and sends only buttons, so the cable never waits for the network. Port 0 is machine 0 and port 1 is machine 1. One state, one hash and one `nc_run` cover both machines and the byte on the cable.

It adds these to the `nc_*` functions, in the order a session calls them:

| Function                                              | Use                                                                                                                                                   |
| ----------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `nc_link_set_clock(unixSeconds)`                      | The date cartridge clocks start from. Both peers pass the same one, or their states differ. From then on the clocks follow the frames.                |
| `nc_link_insert(machine, data, size)`                 | Puts a game in one machine and takes ownership of `data`. Returns 0 on failure. Call it before `nc_load_game`, which fills every machine still empty. |
| `nc_link_sram(machine)`, `nc_link_sram_size(machine)` | Battery memory. Write it after `nc_load_game` and before the first `nc_run`; read it any time.                                                        |
| `nc_link_rtc(machine)`, `nc_link_rtc_size(machine)`   | The cartridge clock as gambatte's `.rtc` file holds it, with size 0 when there is none.                                                               |
| `nc_link_view(machine)`                               | Which machine `nc_video`, `nc_audio` and `nc_sram` show. Local only: it changes no state or hash.                                                     |

Both peers load both games and both saves. `link/link.cpp` schedules the two machines and `link/gambatte.patch` holds the few changes gambatte needs. The infrared port, the four-player adapter and the printer are not emulated.

```bash
python3 netcores/build.py gambatte_link
node netcores/linktest.mjs                  # or: rewind, online, again, probe, time
```

## Nintendo 64

`mupen64plus_next` is Mupen64Plus-Next with GLideN64, the high-level RSP and the cached interpreter. No commercial game has been tested, so the room dialog calls it experimental.

What a page does differently for this core:

- It passes `canvas` to the module factory. The core draws on it with WebGL 2, and `nc_video` stays null.
- A slot is a list of 4 KB memory pages, shared until written, so a save or a load costs microseconds. `nc_slot` returns a flat copy of 8.7 MB; after writing to one, call `nc_slot_written(slot)`.
- `nc_run(0)` draws nothing. It still walks the display list to time the RDP's interrupt.

What keeps two computers in step:

- Nothing the GPU draws is ever copied to emulated memory. Games that read their own picture lose that effect.
- Every NaN that reaches a register has one fixed pattern, since WebAssembly leaves the pattern to the browser.
- Decoded and compiled code is always derived from memory, so states leave it out.

Hot code is compiled to WebAssembly while the game runs, in the background. Compiled code leaves exactly the state the interpreter would, so peers may compile at different moments or not at all. `nc_set_jit(0)` turns it off.

```bash
python3 netcores/build.py mupen64plus_next
node netcores/synctest-gl.mjs mupen64plus_next netcores/dist/sofa-hockey-heavy.z64
BROWSER=firefox xvfb-run node netcores/synctest-gl.mjs mupen64plus_next netcores/dist/sofa-hockey-heavy.z64
```

The script needs Playwright. It rewinds a compiled copy of the game against an interpreted one, then runs random programs both ways. `finalHash` and `programHash` must be equal in every browser, and every counter except the `jit_` ones must be 0.
