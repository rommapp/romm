# Scanning, metadata, files and conversion

## Scanning (`handler/scan_handler.py`, `handler/scan/`)

The scan types, metadata sources and rescan rules live in `handler/scan/sources.py`, the per-source lookups in `handler/scan/lookups.py`, the merge of their answers into a rom's columns in `handler/scan/merge.py`, and the matching of a moved or renamed file to its missing entry in `handler/scan/reassociation.py`. `handler/scan/new_roms.py` stores new ROMs in groups, and `handler/scan/unchanged.py` finds the ROMs a quick scan can skip.

| Type            | Behavior                                                                                  |
| --------------- | ----------------------------------------------------------------------------------------- |
| `NEW_PLATFORMS` | Detect new platform folders only                                                          |
| `QUICK`         | Scan new ROMs and reconcile the files of existing ones, hashing only new or changed files |
| `UPDATE`        | Rescan already-identified ROMs                                                            |
| `UNMATCHED`     | Rescan ROMs without metadata                                                              |
| `COMPLETE`      | Full rescan of everything                                                                 |
| `HASHES`        | Recalculate all file hashes                                                               |

A quick scan first reads the stored files of a batch of ROMs with a few queries, and skips each ROM whose names, sizes and mtimes `fs_rom_handler.is_unchanged` finds unchanged. The others go through `refresh_rom_files`. When `get_rom_files` gains a new reason to change a stored row, `is_unchanged` must return False for it too.

Search terms drop articles and punctuation and are NFKD-normalized; fuzzy results are ranked by Jaro-Winkler similarity.

A user can lock a rom's name, summary, cover, screenshots and manual (`Rom.locked_fields`). Every scan type, a complete rescan included, puts a locked field's stored value back after the merge, and a rematch or unmatch from the edit endpoint leaves it unchanged too. Editing a field locks it.

## Metadata

One handler per provider normalizes its answers into RomM's fields. Sources are queried in the priority order set in `config.yml` (`scan.priority`). The first match wins for each field, and manual overrides take precedence over all of them.

`adapters/services/` holds one HTTP client per external service (IGDB, MobyGames, ScreenScraper, SteamGridDB, RetroAchievements and others), each wrapping that provider's auth, rate limits and response types. They all send through the shared httpx2 client with `send_request` from `adapters/services/provider_http.py`, which sets a total timeout, and most wrap it in `send_with_retries`, which handles timeouts, 429s and lost connections the same way for each of them. The matching handler in `handler/metadata/` turns its answers into RomM's fields. A provider is active when its keys are set or its `*_API_ENABLED` toggle is on (see `env.template`).

Lookups too large to keep in Redis live in read-only SQLite files (`handler/lookup/dump_store.py`), and are read by exact key. A build writes a new file and renames it over the old one, so readers never see a partial store, and only the pages lookups touch stay in memory. The LaunchBox and Switch TitleDB stores are built by their scheduled tasks under `RESOURCES_BASE_PATH/metadata/`, which nginx refuses to serve. The static indexes (MAME, ScummVM, console serial codes, known BIOS hashes) ship as JSON under `handler/metadata/fixtures/` and `models/fixtures/`, and `handler/lookup/fixture_store.py` builds them into a file under the cache path the first time they are read.

## Files and paths

Handlers for roms, assets, firmware, platforms and resources share `FSHandler` (`handler/filesystem/base_handler.py`). Every path built from caller input goes through `validate_path`, which refuses parent references and absolute paths and keeps the result inside the handler's base folder; a symlink an admin placed inside the base is followed on purpose.

Hashing notes:

- **CHD v5:** the SHA1 is read from the header.
- **PICO-8 cartridges (`.p8.png`):** these get special handling.
- **RetroAchievements hash (`ra_hash`):** `rahasher.py` computes it with an algorithm specific to the platform.
- **Non-hashable platforms (Switch, PS3, PS4 and PS5):** hashing is skipped.

## Title IDs

Alongside hashing, scans extract platform-native title IDs from ROM binaries via the optional `sigil` binding (Switch, PlayStation, Nintendo, Xbox and Dreamcast families). Genesis carts have no title ID, so there the scan stores only the save RAM the ROM header describes, and a quick scan skips a cart that has been read. A PS4 game is read only from its own `param.sfo` or a `.zar`, never from its updates or DLC. Extraction does nothing when the binding is absent, and can be turned off with `skip_title_id_extraction`. With rom-converto enabled and `converto.scan_metadata` on, scans also read per-file title IDs with rom-converto, including from the image inside an archive. Rom-converto reads an archive only when the scan did not record its members or one of them has an extension rom-converto's `info` recognizes. The image is unpacked into the temp directory first (under `ROMM_TMP_PATH` when set), at most `ROM_CONVERTO_MAX_CONCURRENCY` at a time per worker. Once the file's row is stored, an archive that rom-converto doesn't recognize, or that timed out, is not read again until the file changes. A run that exits with an error leaves no such mark, so the next scan tries again.

## Download conversion

With rom-converto enabled (`ROM_CONVERTO_ENABLED`, `converto.download_conversion_enabled`), `?format=zso,iso` lists the formats a client can read. A single-file download whose stored format is listed is served as-is. Otherwise the first listed format with a copy cached under `/tmp/romm/cache/converts` (`$ROMM_TMP_PATH/cache/converts` when set) is served. If none is cached, the first format rom-converto can produce is converted. The same request returns the file if that takes only a few seconds, or else it answers `202` with `Retry-After` while the conversion finishes. `406` means no listed format can be served, and `HEAD` reports the same without starting a conversion. Only signed-in, non-kiosk users start conversions. A rom's detail response lists the formats its single file can be converted to in `download_formats`, which is empty when the caller can't start a conversion. A ROM stored in an archive rom-converto opens (`ARCHIVE_SUFFIXES` in `adapters/services/rom_converto.py`) converts only when the scan recorded its members (`archive_members`) and exactly one of them is a disc or ROM image; the converted copy is named after the archive. The scan records members only when it hashes the archive, so archives on platforms RomM never hashes, or scanned with hashing off, get no conversions.

## Library conversion (`convert_library`)

The `convert_library` task runs only with `ROM_CONVERTO_ENABLED` set. It only converts losslessly (no xiso, no pbp, no `cue to-iso`, which keeps only the first track) and only identified ROMs, since a converted file no longer hash-matches a DAT. It stages each output under a `.romm_tmp_` directory beside the ROM, rewrites `.m3u` entries in folder ROMs, and refreshes the ROM's files while the originals are still on disk, so the ROM keeps its id, saves and collections. In one transaction it then moves every user's save channels, the ROM's snapshot hashes and its states' discs from each replaced file to the file that replaced it. A channel on the ROM's sync file (its `channel_file_id`) moves to the new sync file instead when this run wrote that file and the user has no channel of that label there. Only then are the originals (and a cue's tracks) deleted. A failure before that point removes the outputs and puts the playlists back.

An archived ROM converts only when the scan recorded its members with exactly one image, and only when deleting the archive loses nothing: it is unchanged since the scan and holds just the image, or a cue sheet and the tracks it references. Any other archive is left alone and counted as unsupported. An archive that changes while it converts is kept.

## Queueing a scan over HTTP

`POST /api/tasks/scan` takes the options of the `scan` socket event and answers 202 with the queued job; `GET /api/tasks/{id}` follows it, with the counts so far in `meta.scan_stats`. If the body is left out, the whole library gets a quick scan. If `apis` is left out, every enabled metadata source is used. An unknown key answers 422. A scan of named `roms_ids` goes ahead of a queued library scan; any other scan answers 409 while a library scan is queued or running. The route answers 503 when no worker listens on the scan queue.
