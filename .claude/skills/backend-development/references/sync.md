# Device sync and RetroArch Cloud Sync

## Device sync

Coordinates save/state synchronization between devices using three sync modes (`API`, `FILE_TRANSFER`, `PUSH_PULL`). `SyncSession` tracks the lifecycle of a push/pull operation, including optional SSH-based file transfer (`SYNC_SSH_*`). Endpoints live in `endpoints/sync/__init__.py`.

`PUSH_PULL` devices are reached by the server rather than the other way round, and synced by `handler/sync/push_pull/`. A transport (`RemoteFs`, SFTP over `SYNC_SSH_*` today) gives the engine a device's files. A `SaveLocation` says which entries of a directory are saves, a file or a whole folder each, and which ROM each belongs to. The engine keeps one slot per save on the device: it pulls a change as a new version, pushes a newer server version by writing beside the save and renaming it in, and leaves a conflict on both sides. A save whose files are unchanged since the last sync is not downloaded again.

**Consoles** are `PUSH_PULL` devices whose `client` names a `ConsoleProfile` (`ps3`, `ps4`, in `push_pull/consoles.py`). They are reached over FTP (`push_pull/ftp.py`), at a `Device.ip_address` that must be on the local network and in the admin's `SYNC_CONSOLE_HOSTS` (the console counterpart of SSH's known_hosts allowlist), through the server a homebrew runs on them (webMAN MOD on a PS3, GoldHEN on a PS4). A `ConsoleLocation` makes each save folder of the user's `savedata/` a slot of the ROM whose `title_id` the folder name starts with, or whose name matches the title in the save's `PARAM.SFO`. Console saves are signed or sealed per console and user, so a console location is not portable: only versions that console filed go back to it, and no slot is pushed to a console that lacks it. For the same reason a console that has filed saves can't be moved to another `client` or `user_id`.

## RetroArch Cloud Sync (`/api/sync/retroarch`)

A minimal WebDAV surface for RetroArch's Cloud Sync driver, which diffs a JSON
manifest of `{path, hash}` entries instead of listing collections. Point
RetroArch's WebDAV URL at `https://<host>/api/sync/retroarch/` (trailing slash
required) and authenticate with a RomM username and password over HTTP Basic.
Saves and states live under `saves/` and `states/`; `config/`, `thumbnails/` and
`system/` are opaque blobs.

- **Matching:** a file matches a ROM by file name alone (`Super Mario World.srm`
  matches `fs_name_no_ext` `Super Mario World`), so a name shared across
  platforms resolves to the lowest visible ROM id.
- **Cores:** the `core` segment is RetroArch's directory name (e.g. `Snes9x`),
  mapped to and from the asset's `emulator` through
  `sync.retroarch.emulator_names`, so web player saves stay visible. Unknown
  cores round-trip unchanged. Every `emulator` that maps to one folder (e.g.
  `mednafen_psx_hw`, `beetle_psx_hw` and `Beetle PSX HW`) is an alias: the
  manifest lists the newest asset across them, and GET, PUT and DELETE resolve
  a path across them. A PUT stores new assets under the folder's canonical id
  and rewrites an existing one under its own.
- **Save slots:** a `.srm` path maps to the `autosave` versions of its ROM and
  core, listed under the client's spelling of the game (or the ROM's name).
  Once a version exists, the path serves the `default` channel's current save
  when it is native and `may_load` for that core, else the newest version. An
  unslotted save at that path serves only until a version exists. A PUT whose
  bytes differ from the save the path serves adds a version, which files under the
  `default` channel and becomes its next snapshot through `hold_legacy_upload`,
  then prunes that lineage (emulator and extension) to `MAX_SAVES_PER_SLOT`.
  A DELETE removes every
  `autosave` version of it plus the unslotted save. Named slots are never
  touched. Other files (`.rtc`, core-specific saves) and PSP bundles stay single
  unslotted saves, overwritten in place.
- **Held rows:** a save or state a channel snapshot holds is never rewritten or
  deleted. A PUT over a held unslotted save returns 423, a state or PSP bundle
  upload writes a new copy beside it, and a DELETE skips it, answering 423 when
  only held rows are at the path.
- **Version names:** `reserve_version_name` moves a taken tag on a second and
  claims it in Redis, so concurrent or same-second uploads from any endpoint
  never share a file. Every slot prune is scoped to the uploaded save's lineage.
- **Manifest:** assets whose file is gone are flagged `missing_from_fs`. Hashes
  are MD5s of the bytes on disk, Redis-cached by path, size and mtime. A state
  slot lists and serves its newest state on disk, and a PUT revives a newer
  missing one in place. A manifest or GET that finds a file gone flags it and
  resolves again, so an older asset at that path takes its place.
- **PSP:** PPSSPP's `PSP/SAVEDATA/<folder>/` files are stored as one zipped
  `Save` per folder. A folder whose title matches no ROM is buffered in the
  user's `retroarch/psp_pending/` folder until it resolves, or mapped through
  `SYNC_RETROARCH_PSP_SERIAL_MAP`. Clients can't reach `psp_pending/`.
- **Blobs:** `config/`, `thumbnails/` and `system/` belong to no ROM, so they
  are stored per user under `assets/users/<user>/retroarch/` (`FSRetroArchSyncHandler`).
- **Auth:** the router gates itself through `_authorize` so it can answer a 401
  Basic challenge, and sends body-less errors, which RetroArch's client needs.
  The kiosk guest may browse `roms/` but is challenged everywhere else. Uploads
  are capped at `MAX_ASSET_UPLOAD_SIZE_BYTES`.
- **Device:** each manifest fetch registers or touches one RetroArch `Device`
  per user (`client="retroarch"`, `SyncMode.API`), since RetroArch sends no
  install identity.
