"""The webstation broker protocol.

One webstation container replaces the per-emulator mods, and its contract
differs enough to need translating. It hosts a single session behind a
subfolder; activate carries the user, the rom and the save data in one body;
and exit does the save state, the teardown and the save dump together.

The awkward part is save transfer. Activate names the restore archive by
container path, but RomM holds bytes and runs on another host, so an archive
is uploaded first and the path it returns is what activate gets. On the way
out the broker pushes to a callback, which is unreachable in dev mode and
lost on a failed push, so RomM pulls from the export list instead and deletes
what it stored.

Save states round-trip through the same /state-file routes as the other
brokers, just under the subfolder, so RomM holds the library either way. The
difference is that this broker keeps one working slot instead of ten: a slot
sent to it resolves to that one, and a pushed state is only accepted while a
session is up. Reads outlive the session, because exit captures a state and
RomM can only come back for it once the teardown has answered. What is still
missing here is volume, mute and whole-card sync.
"""

import hashlib
import http.client
import json
import logging
import time
import urllib.error
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple
from urllib.parse import quote, urlencode

from fastapi import HTTPException
from redis.exceptions import RedisError

from config import STREAMING_LAUNCH_TIMEOUT, STREAMING_SAVE_TIMEOUT
from handler.database import db_firmware_handler, db_user_handler
from handler.redis_handler import sync_cache
from islands.streaming.config import ResolvedContainer
from islands.streaming.containers import broker, ra_login
from islands.streaming.protocol import ACK_TIMEOUT, WebstationProtocol
from logger.logger import log
from models.user import User


@dataclass(frozen=True)
class ImportSpec:
    """What one (emulator, platform) pair accepts through a declared import."""

    kinds: frozenset[str]
    state_channel: Literal["archive", "push", "none"]
    state_slot: int | None

    def accepts(self, kind: str) -> bool:
        return kind in self.kinds

    def resume_slot(self) -> int | None:
        """The slot an imported state resumes through, or None when it cannot."""
        if self.accepts("state") and self.state_channel != "none":
            return self.state_slot
        return None

    def pickable_kinds(self) -> list[Literal["save", "state"]]:
        """The launch picks a foreign save or state can resume through here."""
        kinds: list[Literal["save", "state"]] = []
        if self.accepts("save"):
            kinds.append("save")
        if self.resume_slot() is not None:
            kinds.append("state")
        return kinds


# Per container and core. A 404 or 422 expires so a broker upgrade is seen
# without a RomM restart; a fallback answer only spans one claim's checks.
_IMPORT_SPEC_TTL = 30.0
_IMPORT_SPEC_MISSING_TTL = 300.0
_IMPORT_SPEC_FALLBACK_TTL = 10.0
_ImportSpecKey = tuple[str, str, str, str | None, bool]
_import_spec_cache: dict[_ImportSpecKey, tuple[float, ImportSpec | None]] = {}

# Shared across web workers, so one that never reached the broker still has it.
_LAST_GOOD_KEY_PREFIX = "romm:streaming:import-spec:"
_LAST_GOOD_TTL_SECONDS = 7 * 24 * 60 * 60


class ImportSpecUnavailable(HTTPException):
    """The broker can't be asked and no earlier answer stands in, so retry later."""

    def __init__(self) -> None:
        detail = "Couldn't reach the streaming container to check this pick, try again"
        super().__init__(status_code=503, detail=detail)


def _parse_import_spec(body: dict[str, Any]) -> ImportSpec | None:
    raw_kinds = body.get("kinds")
    if not isinstance(raw_kinds, list):
        log.warning("import-spec response has no kinds list, treating as unknown")
        return None
    if not all(
        isinstance(entry, dict) and isinstance(entry.get("kind"), str)
        for entry in raw_kinds
    ):
        log.warning("import-spec response has a malformed kind entry, %r", raw_kinds)
        return None
    state_channel = body.get("state_channel")
    if state_channel not in ("archive", "push", "none"):
        log.warning(
            "import-spec response has an unrecognized state_channel, %r",
            state_channel,
        )
        return None
    state_slot = body.get("state_slot")
    return ImportSpec(
        kinds=frozenset(entry["kind"] for entry in raw_kinds),
        state_channel=state_channel,
        state_slot=state_slot if isinstance(state_slot, int) else None,
    )


def import_spec(
    container: ResolvedContainer, emulator: str, platform: str
) -> ImportSpec | None:
    """What this broker accepts as a declared import, or None when nothing or unknown."""
    try:
        return require_import_spec(container, emulator, platform)
    except ImportSpecUnavailable:
        return None


def require_import_spec(
    container: ResolvedContainer, emulator: str, platform: str
) -> ImportSpec | None:
    """What this broker accepts as a declared import, or None when nothing.

    Raises:
        ImportSpecUnavailable: The broker can't be asked and has no earlier answer.
    """
    if not container.is_webstation:
        return None
    # The core is part of the key, so a config edit that changes the core is
    # asked about afresh rather than read from the old core's answer.
    cache_key = (
        container.key,
        emulator,
        platform,
        container.core,
        container.experimental_cores,
    )
    cached = _import_spec_cache.get(cache_key)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    params = {"emulator": emulator, "platform": platform}
    if container.core:
        # Discovery has to answer for the core activate will boot.
        params["core"] = container.core
        if container.experimental_cores:
            params["experimental_cores"] = "1"
    path = container.protocol.session_route(f"/import-spec?{urlencode(params)}")
    try:
        resp = broker.request(container, path, method="GET", timeout=ACK_TIMEOUT)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 404:
            # A broker that answered before is likelier restarting behind a
            # proxy than downgraded, so its last answer stands in.
            try:
                return _last_good_import_spec(cache_key)
            except ImportSpecUnavailable:
                pass
            # Once per worker, not at every expiry of the cached answer.
            if cached is None or cached[1] is not None:
                log.warning(
                    "import-spec not found on %s, the broker predates imports",
                    container.key,
                )
            _no_imports(cache_key, _IMPORT_SPEC_MISSING_TTL)
            return None
        if code == 422:
            # A refused core is fixed by upgrading the broker, so that answer
            # expires sooner than an emulator the broker doesn't know.
            ttl = _IMPORT_SPEC_TTL if container.core else _IMPORT_SPEC_MISSING_TTL
            _forget_last_good(cache_key)
            _no_imports(cache_key, ttl)
            return None
        if code >= 500 or code == 429:
            log.warning("import-spec check failed with HTTP %d", code)
            return _last_good_import_spec(cache_key)
        log.error("import-spec check on %s refused with HTTP %d", container.key, code)
        _no_imports(cache_key, _IMPORT_SPEC_TTL)
        return None
    except urllib.error.URLError, OSError, http.client.HTTPException:
        log.warning("import-spec check unreachable on %s", container.key)
        return _last_good_import_spec(cache_key)
    except ValueError as exc:
        log.error("import-spec response from %s was not JSON, %s", container.key, exc)
        _no_imports(cache_key, _IMPORT_SPEC_TTL)
        return None
    spec = _parse_import_spec(resp) if isinstance(resp, dict) else None
    if spec is None:
        log.error("import-spec response from %s was unreadable", container.key)
        _no_imports(cache_key, _IMPORT_SPEC_TTL)
        return None
    _import_spec_cache[cache_key] = (time.monotonic() + _IMPORT_SPEC_TTL, spec)
    _remember_last_good(cache_key, resp)
    return spec


def _no_imports(cache_key: _ImportSpecKey, ttl: float) -> None:
    # Retrying can't change this answer, so it is cached, not a 503.
    _import_spec_cache[cache_key] = (time.monotonic() + ttl, None)


def _last_good_key(cache_key: _ImportSpecKey) -> str:
    digest = hashlib.sha256(json.dumps(cache_key).encode()).hexdigest()
    return f"{_LAST_GOOD_KEY_PREFIX}{digest}"


def _remember_last_good(cache_key: _ImportSpecKey, body: dict[str, Any]) -> None:
    # The broker's own body, so reading it back runs the same checks.
    try:
        sync_cache.set(
            _last_good_key(cache_key), json.dumps(body), ex=_LAST_GOOD_TTL_SECONDS
        )
    except RedisError:
        log.warning("import-spec answer could not be cached")


def _forget_last_good(cache_key: _ImportSpecKey) -> None:
    try:
        sync_cache.delete(_last_good_key(cache_key))
    except RedisError:
        log.warning("import-spec answer could not be forgotten")


def _last_good_import_spec(cache_key: _ImportSpecKey) -> ImportSpec:
    """The broker's last answer, which a failed check doesn't overturn."""
    try:
        raw = sync_cache.get(_last_good_key(cache_key))
    except RedisError:
        raw = None
    if raw is None:
        raise ImportSpecUnavailable
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    spec = _parse_import_spec(body) if isinstance(body, dict) else None
    if spec is None:
        # Written by another RomM version, or cut short: no answer at all.
        raise ImportSpecUnavailable
    log.info("import-spec check failed, using the broker's last answer")
    _import_spec_cache[cache_key] = (
        time.monotonic() + _IMPORT_SPEC_FALLBACK_TTL,
        spec,
    )
    return spec


# Short-lived, 404s included: a broker upgrade adds the route and a restart can
# change the default, and neither should need a RomM restart to be seen.
_CORES_TTL = 60.0


class _CoresReply(NamedTuple):
    """What a platform's cores route said: its default and each core's
    library name, the folder RetroArch files the core's saves and states in."""

    default: str | None
    library_names: dict[str, str]


_cores_cache: dict[tuple[str, str], tuple[float, _CoresReply]] = {}


def _parse_cores_reply(resp: Any) -> _CoresReply:
    if not isinstance(resp, dict):
        return _CoresReply(None, {})
    value = resp.get("default")
    rows = resp.get("cores")
    library_names = {
        row["core"]: row["library_name"]
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and isinstance(row.get("core"), str)
        and isinstance(row.get("library_name"), str)
        and row["library_name"]
    }
    return _CoresReply(
        value if isinstance(value, str) and value else None, library_names
    )


def _cores_reply(container: ResolvedContainer) -> _CoresReply | None:
    """What this broker's cores route says for the platform, cached briefly.

    None when it can't say: not RetroArch, or the broker unreachable.
    """
    protocol = container.protocol
    if (
        not isinstance(protocol, WebstationProtocol)
        or container.emulator.lower() != "retroarch"
    ):
        return None
    cache_key = (container.key, container.platform)
    cached = _cores_cache.get(cache_key)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    path = protocol.api_route(
        f"/retroarch/cores?platform={quote(container.platform, safe='')}"
    )
    reply = _CoresReply(None, {})
    try:
        resp = broker.request(container, path, method="GET", timeout=ACK_TIMEOUT)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code != 404:
            log.warning("retroarch cores check failed with HTTP %d", code)
            return None
    except urllib.error.URLError, OSError, http.client.HTTPException, ValueError:
        log.warning("retroarch cores check unreachable, not filtering states by core")
        return None
    else:
        reply = _parse_cores_reply(resp)
    _cores_cache[cache_key] = (time.monotonic() + _CORES_TTL, reply)
    return reply


def default_core(container: ResolvedContainer) -> str | None:
    """The core this broker boots for the platform when config names none.

    None when it can't say: not RetroArch, a broker too old, or unreachable.
    """
    reply = _cores_reply(container)
    return reply.default if reply is not None else None


def core_library_name(container: ResolvedContainer, core: str) -> str | None:
    """RetroArch's folder name for `core`, from the reply `default_core` cached
    so a dead broker costs one timeout; None when unknown."""
    cached = _cores_cache.get((container.key, container.platform))
    return cached[1].library_names.get(core) if cached is not None else None


FirmwarePayload = list[dict[str, Any]]
"""The firmware entries the broker's activate takes, from `firmware_payload`."""


def firmware_payload(platform_id: int, library_path: str) -> FirmwarePayload | None:
    """The platform's present firmware, as the broker's activate takes it.

    None when the lookup fails: the firmware is optional, the launch is not.
    """
    try:
        return [
            {
                "file_name": fw.file_name,
                "path": f"{library_path}/{fw.full_path}",
                "size": fw.file_size_bytes,
                "md5": fw.md5_hash or None,
                "sha1": fw.sha1_hash or None,
            }
            for fw in db_firmware_handler.list_firmware(
                platform_ids=[platform_id], missing=False
            )
        ]
    except Exception:
        # A missing BIOS shows in the emulator; a refused launch shows nothing.
        log.exception("could not list firmware for platform %s", platform_id)
        return None


_FIRMWARE_NAMES_SHOWN = 10
"""How many failed file names one warning lists before it just counts."""

_FIRMWARE_NAME_CHARS = 128
"""How much of one failed file name the warning shows."""

_FIRMWARE_BUCKETS = ("placed", "unchanged", "kept", "skipped", "failed")
"""The lists a broker firmware report carries."""


def _log_firmware_report(
    container: ResolvedContainer, emulator: str, report: object
) -> None:
    """Log the counts in the broker's firmware report, and warn about any file
    it could not place."""
    if not isinstance(report, dict) or not all(
        isinstance(report.get(key), list) for key in _FIRMWARE_BUCKETS
    ):
        log.warning(
            "broker on %s sent an unreadable firmware report for %s",
            container.key,
            emulator,
        )
        return
    counts = {key: len(report[key]) for key in _FIRMWARE_BUCKETS}
    # An empty report on every launch would be noise at info level.
    level = logging.INFO if any(counts.values()) else logging.DEBUG
    log.log(level, "broker firmware on %s for %s, %s", container.key, emulator, counts)
    failed = report["failed"]
    if failed:
        shown = ", ".join(
            (
                repr(name[:_FIRMWARE_NAME_CHARS])
                if isinstance(name, str)
                else f"<{type(name).__name__}>"
            )
            for name in failed[:_FIRMWARE_NAMES_SHOWN]
        )
        more = len(failed) - _FIRMWARE_NAMES_SHOWN
        log.warning(
            "broker on %s could not place %d firmware file(s) for %s: %s%s "
            "(the broker log has the reason for each)",
            container.key,
            len(failed),
            emulator,
            shown,
            f" and {more} more" if more > 0 else "",
        )


def _game_body(
    container: ResolvedContainer,
    *,
    emulator: str,
    user: User,
    rom: dict[str, Any] | None,
    gui_language: str | None,
    archive_path: str | None,
    resume_slot: int | None,
    memory_card_synced: bool,
    firmware: FirmwarePayload | None,
) -> tuple[dict[str, Any], str | None]:
    """The game half of a launch body, shared by activate and swap-in.

    `rom` is omitted for emulators the broker registers with requires_rom
    False, the desktop being the one that matters here. `firmware` comes from
    `firmware_payload`; a broker without firmware sync ignores it.

    Returns:
        The body, and the core it asks for or None when it asks for none.
    """
    body: dict[str, Any] = {"emulator": emulator}
    # The core belongs to the platform's emulator; the desktop boots none.
    core = (
        container.core if rom is not None and emulator == container.emulator else None
    )
    if rom is not None:
        # Only a configured core goes out, so an unconfigured platform's body is
        # what a broker without core support has always read.
        body["rom"] = {**rom, "core": core} if core else rom
        if core and container.experimental_cores:
            body["rom"]["experimental_cores"] = True
        # Re-read, since `user` may predate a link or unlink.
        fresh = db_user_handler.get_user(user.id)
        if fresh and (login := ra_login.ra_login_for_activate(fresh)):
            body["retroachievements"] = login
    if gui_language:
        # Describes the player, not the rom, so it goes alongside `rom` rather
        # than inside it and is sent for a romless launch too.
        body["gui_language"] = gui_language
    save: dict[str, Any] = {}
    if archive_path:
        save["archive"] = archive_path
    if resume_slot is not None:
        save["resume_slot"] = resume_slot
    if memory_card_synced:
        # The card travels on its own routes, so the broker leaves it out of
        # both the archive it restores and the one it dumps at exit.
        save["memory_card_synced"] = True
    if save:
        body["save"] = save
    if firmware is not None:
        body["firmware"] = firmware
    return body, core


def _post_launch(
    container: ResolvedContainer,
    route: str,
    body: dict[str, Any],
    emulator: str,
    core: str | None,
) -> dict[str, Any]:
    """POST a launch body (activate or swap-in) and check the core it booted.

    Raises HTTPException the same way commands.launch does.
    """
    path = container.protocol.session_route(route)
    try:
        resp = broker.request(
            container,
            path,
            body=body,
            timeout=STREAMING_LAUNCH_TIMEOUT,
        )
    except urllib.error.HTTPError as exc:
        # The body can carry the user's RA token, which a broker may echo back.
        broker.raise_http_error(exc, show_detail="retroachievements" not in body)
    except (urllib.error.URLError, OSError) as exc:
        broker.raise_unreachable(
            exc,
            "the webstation broker",
            broker.broker_url(container, path),
            "Check that the container is running and its broker port is "
            "reachable from the RomM host.",
        )

    resp = resp if isinstance(resp, dict) else {}
    report = resp.get("firmware")
    log.info(
        "broker %s, %s",
        "activated session" if route == "/activate" else "swapped in a game",
        {k: v for k, v in resp.items() if k != "firmware"},
    )
    if report is not None:
        # An older broker, or one with firmware sync off, sends no report.
        _log_firmware_report(container, emulator, report)
    if not isinstance(resp.get("core_tier"), str):
        resp.pop("core_tier", None)
    if core and resp.get("core") != core:
        # An older broker drops the field and boots its default; a dump at exit
        # would file that core's saves under this platform, so ask for none.
        log.warning(
            "broker booted core %s, not the configured %s, ending the session",
            resp.get("core"),
            core,
        )
        # The broker refuses every activate while this game runs, and releasing
        # the claim leaves nothing behind to stop it, so one lost exit is retried.
        if exit_session(container, 0, save=False) is None and (
            exit_session(container, 0, save=False) is None
        ):
            log.error("wrong-core game on %s is still running", container.key)
        raise HTTPException(
            status_code=502,
            detail=(
                "This broker doesn't support `core:`. Upgrade the container, "
                f"or remove `core: {core}` from the "
                f"{container.platform} platform in config.yml."
            ),
        )
    return resp


def activate(
    container: ResolvedContainer,
    *,
    session_id: str,
    user: User,
    emulator: str,
    rom: dict[str, Any] | None = None,
    gui_language: str | None = None,
    archive_path: str | None = None,
    resume_slot: int | None = None,
    memory_card_synced: bool = False,
    multiplayer: bool = False,
    firmware: FirmwarePayload | None = None,
) -> dict[str, Any]:
    """POST /activate. Raises HTTPException the same way commands.launch does."""
    game, core = _game_body(
        container,
        emulator=emulator,
        user=user,
        rom=rom,
        gui_language=gui_language,
        archive_path=archive_path,
        resume_slot=resume_slot,
        memory_card_synced=memory_card_synced,
        firmware=firmware,
    )
    body: dict[str, Any] = {
        "session_id": session_id,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.username,
        },
        "multiplayer": multiplayer,
        **game,
    }
    return _post_launch(container, "/activate", body, emulator, core)


def swap_in(
    container: ResolvedContainer,
    *,
    emulator: str,
    user: User,
    rom: dict[str, Any],
    gui_language: str | None = None,
    archive_path: str | None = None,
    resume_slot: int | None = None,
    memory_card_synced: bool = False,
    firmware: FirmwarePayload | None = None,
) -> dict[str, Any]:
    """POST /swap-in: launch the next game into the room a swap-out left waiting.

    Raises HTTPException as activate does. A broker 409 arrives as a 502 that names it.
    """
    body, core = _game_body(
        container,
        emulator=emulator,
        user=user,
        rom=rom,
        gui_language=gui_language,
        archive_path=archive_path,
        resume_slot=resume_slot,
        memory_card_synced=memory_card_synced,
        firmware=firmware,
    )
    return _post_launch(container, "/swap-in", body, emulator, core)


def swap_out(container: ResolvedContainer, slot: int) -> dict[str, Any]:
    """POST /swap-out: save and stop the room's game, keeping the room open.

    Returns:
        The broker's exit report, carrying the outgoing `game_id` and the
        `state_slot` its state was saved into.

    Raises:
        HTTPException: with the broker's own status (400 cannot swap, 409 busy
            or nothing to swap, 502 the state did not save) or 503 when the
            broker could not be reached; the game keeps running.
    """
    path = container.protocol.session_route(f"/swap-out?slot={slot}")
    try:
        resp = broker.request(container, path, timeout=STREAMING_SAVE_TIMEOUT)
    except urllib.error.HTTPError as exc:
        error_body = broker.broker_error_body(exc)
        try:
            parsed: Any = json.loads(error_body)
        except ValueError:
            parsed = None
        detail = parsed.get("detail") if isinstance(parsed, dict) else None
        raise HTTPException(
            status_code=exc.code if exc.code in (400, 409, 502) else 502,
            detail=detail if isinstance(detail, str) else "The broker refused the swap",
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.error("broker swap-out failed on %s: %s", container.key, exc)
        raise HTTPException(
            status_code=503, detail="Could not reach the webstation broker"
        ) from exc
    return resp if isinstance(resp, dict) else {}


def session_status(container: ResolvedContainer) -> dict[str, Any] | None:
    """GET /api/session/status, or None when the broker did not answer."""
    body = broker.request_safe(
        container,
        container.protocol.session_route("/status"),
        "status",
        method="GET",
        timeout=ACK_TIMEOUT,
    )
    return body if isinstance(body, dict) else None


def launch_phase(container: ResolvedContainer) -> str | None:
    """GET /api/session/status, reduced to the extraction phase it reports.

    The broker sets this while it unpacks a pkg or archive, which is the part
    of an activate long enough that the player needs to see something. None
    covers every other answer: no session, a launch already past extraction,
    or a broker that did not reply.
    """
    body = session_status(container)
    if body is None:
        return None
    phase = body.get("extraction_phase")
    return phase if isinstance(phase, str) else None


def _take_seat(
    container: ResolvedContainer,
    user_id: int,
    username: str,
    permission: Literal["participant", "readonly"],
    action: str,
) -> dict[str, Any] | None:
    body = broker.request_safe(
        container,
        container.protocol.session_route("/join"),
        action,
        body={
            "user": {"id": user_id, "username": username, "display_name": username},
            "permission": permission,
        },
        timeout=ACK_TIMEOUT,
    )
    return body if isinstance(body, dict) else None


def join(container: ResolvedContainer, user: User) -> dict[str, Any] | None:
    """POST /api/session/join. The broker's answer, or None if it refused.

    The broker mints the seat and replies with a landing URL carrying the new
    viewer's own token. Nothing here grants control of the container: every
    control route still goes through access.assert_session_owner.
    """
    return _take_seat(container, user.id, user.username, "participant", "join")


def unseat(container: ResolvedContainer, user_id: int, username: str) -> bool:
    """Close a guest's seat and stream, leaving the rest of the room as it is.

    The broker has no route for this, but seating a user again replaces their
    seat and drops its token. The new seat's URL is never handed out.
    """
    return _take_seat(container, user_id, username, "readonly", "unseat") is not None


def exit_session(
    container: ResolvedContainer, slot: int, save: bool = True
) -> dict[str, Any] | None:
    """POST /exit. Best-effort, the caller is already tearing the session down.

    Slot 0 is a real slot on this broker (it keeps one working slot), so the
    request carries it like any other and the save flag, not the number, is
    what says whether a state is wanted at all.
    """
    query = f"?slot={slot}" + ("" if save else "&save=0")
    body = broker.request_safe(
        container,
        container.protocol.session_route(f"/exit{query}"),
        "exit",
        timeout=STREAMING_SAVE_TIMEOUT,
    )
    return body if isinstance(body, dict) else None


def upload_archive(
    container: ResolvedContainer, name: str, content: bytes
) -> str | None:
    """PUT a save archive and return the container path activate wants."""
    body = broker.put_binary_json(
        container,
        container.protocol.session_route(f"/imports/{quote(name, safe='')}"),
        content,
        "archive upload",
        content_type="application/zip",
        timeout=broker.TRANSFER_TIMEOUT,
    )
    if not body or not body.get("path"):
        return None
    return str(body["path"])


def exports(container: ResolvedContainer) -> list[dict[str, Any]] | None:
    """Save archives waiting on the container, newest first, or None when the broker failed."""
    body = broker.request_safe(
        container,
        container.protocol.session_route("/exports"),
        "export list",
        method="GET",
        timeout=ACK_TIMEOUT,
    )
    if body is None:
        return None
    exports = body.get("exports") if isinstance(body, dict) else None
    return exports if isinstance(exports, list) else []


def collect_export(container: ResolvedContainer, name: str) -> bytes | None:
    """Download one archive and drop the container's copy once it is in hand.

    The name comes from the broker's own listing, so it is escaped whole: a
    slash or a `..` in it would otherwise address a different broker route.
    """
    result = broker.get_binary_safe(
        container,
        container.protocol.session_route(f"/exports/{quote(name, safe='')}"),
        "export download",
        max_bytes=broker.SAVE_FILE_MAX_BYTES,
        timeout=broker.TRANSFER_TIMEOUT,
    )
    if result is None:
        return None
    broker.request_safe(
        container,
        container.protocol.session_route(f"/exports/{quote(name, safe='')}"),
        "export delete",
        method="DELETE",
        timeout=ACK_TIMEOUT,
    )
    return result[1]
