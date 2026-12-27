# Authentication, permissions and visibility

## Credentials

`HybridAuthBackend` tries the session cookie, then the `Authorization` header (Basic, an `rmm_` client token, or a JWT), then kiosk mode. A request that sends both a session and a header acts as the session's user.

A reset link is emailed when SMTP is set up, the user has an address and `ROMM_BASE_URL` is shareable, at most once a minute per user. Otherwise it is written to the log for an admin to pass on. The link is built from `ROMM_BASE_URL`, never the request's `Host`.

## Roles, scopes and permission groups

There are two roles (`models/user.py`): `admin` bypasses every permission check, and `user` gets its access entirely from a **permission group** plus per-user overrides (`handler/auth/permissions.py`). Viewer and editor are system permission groups, not roles.

Two layers apply to every request:

1. **Scopes** (`Scope` in `handler/auth/constants.py`) are carried by the credential and checked by `@protected_route`. A user's scopes are projected from their group and overrides (`User.oauth_scopes`), so they shrink when the group does.
2. **Grants** come from the caller's permission group. Each allows an action on an entity, optionally for "own items only", and is checked in the endpoint (`handler/auth/dependencies.py`).

Most entities line up with a scope; `streaming` and `emulation` have none. A `read` grant shows streaming and lets the user join someone else's session, while an "own items only" `read` shows streaming but doesn't let them join. Starting a session takes `read` and `write`. A user who loses the grant keeps control of a session they already hold.

`emulation` covers the in-browser players (EmulatorJS, Ruffle, js-dos, PICO-8, EasyRPG, Parchment, HTML5). A `read` grant lets the user play in the browser and join someone else's netplay room, and an "own items only" `read` lets them play but not join. Hosting a room takes `read` and `write`. A password room admits anyone with the password, so the invite stands in for the grant. ROM files are also served for downloads, so the grant hides the players in the UI and is enforced on the netplay sockets, the room list, the EasyRPG file route and the HTML5 file route.

An HTML5 game runs on RomM's own origin with the session cookie, so it can do whatever the user playing it can. `ENABLE_HTML5` is therefore off by default, and the route serves only ROMs on the `browser` platform and refuses a page opened outside the player (`Sec-Fetch-Dest: document`, which browsers send only over HTTPS and on localhost). The Content Security Policy on its files keeps ordinary games from calling other sites, and does not contain a hostile one.

## Visibility is access control

A rom or platform hidden from a user, directly or by age limit, must be unreachable for them, not only absent from lists. Firmware follows its platform.

- A single fetch goes through `visible_rom_or_404`, `visible_platform_or_404` or `visible_firmware_or_404`. Each raises the same 404 whether the entity is missing or hidden, and never a 403.
- A list query filters by the caller's `RomVisibilityFilter` in SQL, before any limit. Handler queries take the filter as a required argument, and a system caller passes `UNRESTRICTED` explicitly.
- A save, state or screenshot reached only by its owner goes through `owned_rom_asset_or_404`. A save or state another user may read because it is public goes through `readable_rom_asset_or_404`, so sharing never overrides rom visibility.
- A socket broadcast goes to the rom's audience only.

Files under `/assets/romm/resources/` are served by nginx without auth and are out of scope.

## CSRF

- Cookie `romm_csrftoken` (signed with `itsdangerous`) and header `x-csrftoken` must match and carry the authenticated user's ID.
- The check is skipped for requests with an `Authorization: Bearer` or `Basic` header, and for the token exchange, pairing status and socket paths (see `CSRFMiddleware` for the exempt list).

## Sessions

- The session cookie is `romm_session`. It is `HttpOnly`, and its `SameSite` is `lax` with OIDC and `strict` otherwise.
- A password change calls `clear_user_sessions(user_id)`, which clears all of the user's sessions.
- Removing a session (logout, revoke) disconnects the sockets it opened on both `/ws` and `/netplay`, which would otherwise keep their `user:{id}` and `admin` rooms or their netplay access.
