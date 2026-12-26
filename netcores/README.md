# Netplay cores

Emulator cores built for netplay: no RetroArch, no clock, no main loop. JavaScript says when a frame runs and which buttons are held, so a session can rewind and replay frames. The session itself is `frontend/src/islands/netplay/rollback/`.

- `cores.json` pins the commit of every core and the Emscripten version. Two players stay in step only on identical builds, so each build's hash is written beside it and compared before a game starts.
- `builds.json` holds the hash each build must have. The Docker image builds the cores itself and stops on any other hash, so run `build.py --pin` after changing a core, its flags or the shim.
- `shim/netcore.c` is the libretro frontend. Every core exports the same `nc_*` functions.
- `homebrew/` holds the test games, all written for this project. No other game is ever committed or downloaded.

```bash
source /path/to/emsdk/emsdk_env.sh          # the version in cores.json
python3 netcores/build.py fceumm            # writes netcores/dist/
sh netcores/homebrew/build.sh               # needs cc65
node netcores/synctest.mjs fceumm netcores/dist/sofa-pong.nes
```

`synctest.mjs` rewinds and replays a core on wrong guesses and compares every state with a copy that never rewound. A core joins the netplay list only when it passes.
