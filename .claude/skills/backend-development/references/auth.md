# Authentication, permissions and visibility

## Credentials

`HybridAuthBackend` tries the session cookie, then the `Authorization` header (Basic, an `rmm_` client token, or a JWT), then kiosk mode. A request that sends both a session and a header acts as the session's user.

Wrong passwords are counted per account and address (`handler/auth/password_attempts.py`), whichever way they arrive: the login form, `/token`, Basic auth or the current password of an account edit. A password counts before it is checked, so guesses sent together share the limit, and the attempt is given back when it was right. Repeats of one password count once, so a client holding an outdated one doesn't use up the attempts of the person beside it. Check a password with `authenticate_user` or `check_password_attempt`, not `verify_password`.

An invite works only while the account that created it could still create it.

A reset link is emailed when SMTP is set up, the user has an address and `ROMM_BASE_URL` is shareable, at most once a minute per user. Otherwise it is written to the log for an admin to pass on. The link is built from `ROMM_BASE_URL`, never the request's `Host`.

## Roles, scopes and permission groups

There are two roles (`models/user.py`): `admin` bypasses every permission check, and `user` gets its access entirely from a **permission group** plus per-user overrides (`handler/auth/permissions.py`). Viewer and editor are system permission groups, not roles.

Two layers apply to every request:

1. **Scopes** (`Scope` in `handler/auth/constants.py`) are carried by the credential and checked by `@protected_route`. A user's scopes are projected from their group and overrides (`User.oauth_scopes`), so they shrink when the group does.
2. **Grants** come from the caller's permission group. Each allows an action on an entity, optionally for "own items only", and is checked in the endpoint (`handler/auth/dependencies.py`).

Most entities line up with a scope; `streaming` and `emulation` have none. A `read` grant shows streaming and lets the user join someone else's session, while an "own items only" `read` shows streaming but doesn't let them join. Starting a session takes `read` and `write`. A user who loses the grants, sight of the game or their account loses a running session too, and their seat in someone else's (`islands/streaming/sessions/revocation.py`); the room's other viewers keep watching. A changed age rating does the same through `close_unplayable_games`, which a new writer of rating metadata calls once per batch, not per ROM.

`emulation` covers the in-browser players (EmulatorJS, Ruffle, js-dos, PICO-8, EasyRPG, Parchment). A `read` grant lets the user play in the browser and join someone else's netplay room, and an "own items only" `read` lets them play but not join. Hosting a room takes `read` and `write`. A password room admits anyone with the password, so the invite stands in for the grant. ROM files are also served for downloads, so the grant hides the players in the UI and is enforced on the netplay sockets, the room list and the EasyRPG file route.

## Visibility is access control

A rom or platform hidden from a user, directly or by age limit, must be unreachable for them, not only absent from lists. Firmware follows its platform.

- A single fetch goes through `visible_rom_or_404`, `visible_platform_or_404` or `visible_firmware_or_404`. Each raises the same 404 whether the entity is missing or hidden, and never a 403.
- A list query filters by the caller's `RomVisibilityFilter` in SQL, before any limit. Handler queries take the filter as a required argument, and a system caller passes `UNRESTRICTED` explicitly.
- An answer derived from several roms (a count, a sibling check, a picked representative, a collage) applies the filter before it groups, counts or picks one. A smart collection's cached membership uses its owner's visibility, and `emit_permissions_changed` queues its refresh.
- A save, state or screenshot reached only by its owner goes through `owned_rom_asset_or_404`. A save or state another user may read because it is public goes through `readable_rom_asset_or_404`, so sharing never overrides rom visibility.
- A socket broadcast goes to the rom's audience only.

Files under `/assets/romm/resources/` are served by nginx without auth and are out of scope.

## CSRF

- Cookie `romm_csrftoken` (signed with `itsdangerous`) and header `x-csrftoken` must match and carry the authenticated user's ID.
- The check is skipped for requests with an `Authorization: Bearer` or `Basic` header, and for the token exchange, pairing status and socket paths (see `CSRFMiddleware` for the exempt list).

## Sessions

- The session cookie is `romm_session`. It is `HttpOnly`, and its `SameSite` is `lax` with OIDC and `strict` otherwise.
- A password change or disabling the account revokes all of the user's sessions, OAuth tokens and reset links (`apply_user_update`).
- A role change calls `apply_role_change(user)`, which also moves the user's open sockets in or out of the admins' room.
- Removing a session (logout, revoke) disconnects the sockets it opened on both `/ws` and `/netplay`, which would otherwise keep their `user:{id}` and `admin` rooms or their netplay access.
