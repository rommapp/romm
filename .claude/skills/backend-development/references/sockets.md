# Socket.IO servers, rooms and events

## Servers

There are two Socket.IO servers. Both are backed by Redis for horizontal scaling, each on its own channel:

| Server                   | Mount      | Purpose                              |
| ------------------------ | ---------- | ------------------------------------ |
| `socket_handler`         | `/ws`      | Scan progress, general notifications |
| `netplay_socket_handler` | `/netplay` | Netplay room management              |

Netplay clients may be anonymous guests and name their own rooms, so they must never see the `user:{id}` or `admin` rooms. `socket_handler.emit_to_user(user_id, event, payload)` pushes to one user's open tabs from the web process or a worker. Registered devices connect to the `/devices` namespace of the `/ws` server (see [Devices](#devices-namespace-devices-on-wssocketio) below); rooms and events are per namespace, so the web UI never receives device traffic.

## Scan progress (`/ws`)

A scan emits `scan:update_stats` with its counts after each platform or rom, `scan:log` for log lines, and `scan:stop` when it completes or is cancelled.

Scan events go to `user:{id}` rooms through `handler/scan/audience.py`, which re-reads every enabled user's visibility before each platform. `scan:scanning_platform` and `scan:scanning_rom` reach only the users who can see that platform or rom. The `scan:scanning_rom` sent before a rom's metadata lookup skips users with an age rule while the rom's age rating is unknown; they get the event sent after identification instead. The counts in `scan:update_stats` and `scan:done`, and the reason in `scan:done_ko`, reach only users with nothing hidden; the others get null counts and a generic reason.

## Notifications (`/ws`)

These events go to the user's own `user:{id}` room: `notifications:new` when a notification is stored, and `notifications:read` or `notifications:dismissed` when another tab marks some read or dismisses them, so every tab stays in step.

## Netplay (`/netplay`, `islands/netplay/`)

Rooms are authorized per ROM. A socket is identified once, at `connect`, from its session cookie or, failing that, a client token sent the same way as on `/devices`. It is closed when that login session or token is revoked (token sockets are tracked under `netplay_token_sockets:{id}`). The identity is reloaded on every gated event so a disabled account, or an expired or deleted token, loses access without waiting for a reconnect. A token socket acts within the token's effective scopes. `open-room` requires a logged-in user with `roms.read` who can see the ROM being played. `join-room` into a room with a password requires that password (sent as `password` beside `extra`), which is the guest invite path; a room without one requires the same access as `open-room`. `GET /api/netplay/list` requires `roms.read` and answers 404 for a ROM the caller cannot see, through the same guard the other ROM endpoints use. WebRTC signals relay only between peers of the same room, and leaving the room ends that relay. Room state lives in Redis.

A room has a `mode`. `stream`, the default and the only one EmulatorJS knows, sends the host's video to the guests. In a `rollback` room every side runs the game and only button presses travel, over WebRTC or, when that fails, the `input` event:

- Every player loads the game from the server, so each must be signed in and see the ROM. A room password is an extra condition there, never a way around that check.
- The room records the `core` and its `build` (the hash of the wasm), and a joiner with another one is refused.
- Player entries gain `game_id`, a stable `slot` (0 for the opener, then the lowest free one) and `connected`. Account IDs stay in the room's `seats`, which peers are never sent.
- A dropped player keeps the seat for `REJOIN_GRACE_SECONDS`, and the same user gets it back by joining again. `leave-room` frees it at once.
- A `link` room is a Game Boy link cable: each of the two players brings their own game, and since both games run on both sides, each player must see both.
- `input`, `data-message` and `snapshot` payloads over `MAX_RELAY_BYTES` are dropped.

Every change to a room happens under `netplay_handler.lock`, which holds across workers and covers the `users-updated` it causes, so slots never collide and peers never get an older player list last. `ROLLBACK_CORES_BY_PLATFORM` and `LINK_CORES_BY_PLATFORM` in `utils/emulatorjs_cores.py` name the cores per platform, and the heartbeat lists only those whose build (`netcores/`) the install ships.

## Devices (namespace `/devices` on `/ws/socket.io`)

Only a registered device connects, with a client token bound to it (`ClientToken.device_id`) that holds `devices.read`, sent as `token` in the handshake auth payload or as an `Authorization: Bearer` header. A browser session is never accepted, and every connection is refused while `DEVICE_INSTALL_ENABLED` is off. Connecting bumps the token's `last_used_at` and the device's `last_seen`; capabilities travel over the device REST endpoints. The socket joins `device:{device_id}` in the namespace. It also joins the owner's `user:{id}` when the token holds `me.read`, to get everything `emit_to_user` sends (such as notifications), and `activity:user:{id}` when it holds `roms.user.read`, to get `activity:update` and `activity:clear` with the same audience as on `/ws`. It is closed when its token is deleted, regenerated or re-paired, its device or owner is deleted, its owner is disabled, or its owner's permissions change, and within 30 seconds of the token's `expires_at`. Each open socket refreshes `device_presence:{device_id}` and its token's `device_token_sockets:{id}` every 30 seconds. The presence key lapses 90 seconds after the last refresh, and a socket is removed from it on disconnect. A device that polls the claim route instead sets `device_claim_presence:{device_id}` on each claim, which lapses after the same 90 seconds. `GET /api/devices/online` lists the caller's devices for which either key is live, and answers 404 while `DEVICE_INSTALL_ENABLED` is off. The per-token socket sets exist only to close sockets on revocation and are never used to report presence.

| Event               | Direction              | Description                                                |
| ------------------- | ---------------------- | ---------------------------------------------------------- |
| `install:queued`    | Server to device       | `{id, rom_id}`: an install request is waiting              |
| `install:cancelled` | Server to device       | `{id, rom_id}`: the owner cancelled a pending or taken one |
| `install:updated`   | Server to owner on `/` | An `InstallRequestSchema` changed status                   |

An install request exists only while it is `pending` or `taken`. It lives in Redis as JSON under `install:req:{id}`, indexed by `install:device:{device_id}` and `install:rom:{user_id}:{rom_id}`; `install:active:{user_id}:{device_id}:{rom_id}` names the one live request per rom and device, so creating a second one returns the first. A live request expires `DEVICE_INSTALL_REQUEST_TTL_DAYS` after its last change (or never, when that is 0), so an abandoned one doesn't stay forever. A request carries the rom's game, update and DLC files on disk; creating one answers 400 for a rom without any, for a rom on a platform in `DEVICE_INSTALL_EXCLUDED_PLATFORM_SLUGS`, and for a device whose `capabilities` lack `remote_install`.

The owner creates requests (`POST /api/devices/{device_id}/installs`), reads a rom's live ones (`GET /api/roms/{id}/installs`) and cancels one still pending or taken (`DELETE /api/devices/{device_id}/installs/{id}`).

Every client drains its queue through `POST /api/devices/{device_id}/installs/claim`, which moves all pending requests to `taken` in one Redis transaction and returns every request the device holds as `taken`, so a device that lost a claim's response gets them back on its next claim. Only newly taken requests emit `install:updated`. The socket is optional: a client holding it claims on `install:queued`, and one that cannot hold a socket polls the claim route on its own schedule. Only a client token bound to the device claims or reports. A report (`PUT /api/devices/{device_id}/installs/{id}`) names `done`, `already_installed` or `failed` for a taken request.

Each operation checks the status it needs and writes inside one Redis `WATCH` transaction: a claim takes only pending requests, a report needs a taken one, and a cancel needs a pending or taken one. A request in another live status answers 409. A report or a cancel ends the request: the server emits `install:updated` with the final status, deletes the request, its index entries and its `install:active` key in the same transaction, and for a report notifies the owner (`device_install_completed` or `device_install_failed`, with the reason). A report or cancel for a request that doesn't exist answers 404, so a device treats a 404 on a retried report as already handled, and a cancel racing a report cannot both succeed. A cancel racing a claim either keeps the request out of that claim or cancels it after the claim has taken it. Deleting a device, or its owner, drops the device's live requests.
