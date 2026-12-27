# Netplay cores

Emulator cores built for netplay: no RetroArch, no clock, no main loop. JavaScript says when a frame runs and which buttons are held, so a session can rewind and replay frames. The session itself is `frontend/src/islands/netplay/rollback/`.

- `cores.json` pins the commit of every core and the Emscripten version. Two players stay in step only on identical builds, so each build's hash is written beside it and compared before a game starts.
- `builds.json` holds the hash each build must have. The Docker image builds the cores itself and stops on any other hash, so run `build.py --pin` after changing a core, its flags or the shim.
- `shim/netcore.c` is the libretro frontend. Every core exports the same `nc_*` functions.
- `homebrew/` holds the test games, all written for this project. No other game is ever committed or downloaded.

```bash
source /path/to/emsdk/emsdk_env.sh          # the version in cores.json
python3 netcores/build.py fceumm            # writes netcores/dist/
sh netcores/homebrew/build.sh               # needs cc65 and sdcc
node netcores/synctest.mjs fceumm netcores/dist/sofa-pong.nes
```

`synctest.mjs` rewinds and replays a core on wrong guesses and compares every state with a copy that never rewound. A core joins the netplay list only when it passes.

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
