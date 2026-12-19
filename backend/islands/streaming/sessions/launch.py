"""Starting a game on a container the claim already won.

Detached from the request that asked for it: an activate blocks through pkg
and archive extraction, minutes on a large title, so the room URL and the
progress behind it reach the player over the socket instead.
"""

import asyncio
from collections.abc import Callable
from typing import Any, Literal, NamedTuple

from fastapi import HTTPException

from islands.streaming import background
from islands.streaming.config import ResolvedContainer
from islands.streaming.containers import broker, commands, webstation
from islands.streaming.notices import push_to_user
from islands.streaming.responses import (
    LaunchFailedPayload,
    LaunchPhasePayload,
    LaunchReadyPayload,
)
from islands.streaming.session_store import (
    StreamingSession,
    hold_session_claim,
    set_session_disc,
    stamp_launched,
)
from islands.streaming.sessions import lifecycle
from islands.streaming.sync import imports, memory_cards, saves, states
from islands.streaming.sync.lanes import (
    LaneRef,
    exit_lane,
    lane_record,
    supports_lanes,
)
from logger.logger import log
from models.assets import MemoryCard, Save, State
from models.rom import Rom
from models.user import User

# Whether a resume state had to ride the import archive, and if it made it in.
ResumeImport = Literal["none", "imported", "lost"]


def rom_label(rom: Rom) -> str:
    return rom.name or rom.fs_name_no_ext


def rom_body(
    rom: Rom, rom_name: str, platform: str, rom_path: str, rom_language: str | None
) -> dict[str, Any]:
    """The `rom` block of a webstation launch, shared by activate and swap-in."""
    return {
        "id": rom.id,
        "name": rom_name,
        "platform": platform,
        "language": rom_language,
        "path": rom_path,
        "title_id": rom.title_id,
        "save_target": rom.save_target,
        "save_target_layout": rom.save_target_layout,
    }


class Restored(NamedTuple):
    """The save archive a launch restores, and what the session records of it."""

    archive_path: str | None
    save_id: int | None
    save_hash: str | None
    without_state: bool
    # Where the exit files its save, as `lanes.exit_lane` decided.
    lane: LaneRef | None = None


def resumes_on_launch(
    container: ResolvedContainer,
    wants_resume: bool,
    resume_import: ResumeImport,
    archive_path: str | None,
) -> bool:
    """Whether the launch should resume, given what actually reached the container.

    An import that lost the state, or an archive-resume broker with no archive,
    leaves nothing of the player's to resume from.
    """
    return (
        wants_resume
        and resume_import != "lost"
        and not (container.resumes_from_archive and archive_path is None)
    )


async def launch_with_fallback(
    container: ResolvedContainer,
    user_id: int,
    rom: Rom,
    restored: Restored,
    native_fallback: bool,
    launch: Callable[[str | None], Any],
) -> tuple[Any, Restored]:
    """Launch with `restored`; a refused default save boots the newest native archive.

    Args:
        native_fallback: `restored` holds only a default save, so a refusal of
            it is retried with the newest native archive instead of raised.
        launch: starts the game with the given archive path.
    """
    try:
        return await asyncio.to_thread(launch, restored.archive_path), restored
    except broker.ImportRefusedError as exc:
        if not native_fallback:
            raise
        # The broker checks an import at launch, after the upload took it.
        log.warning("default save refused, booting the newest archive: %s", exc)
    newest = await asyncio.to_thread(
        saves.restorable_for, user_id, rom.id, container, None
    )
    archive_path = await saves.hydrate_saves_to_webstation(rom.id, container, newest)
    save_id, save_hash = saves.restored_ref(newest, archive_path)
    # The newest archive boots in place of the refused save. If there is
    # none, the game boots blank.
    lane = await asyncio.to_thread(
        exit_lane,
        user_id,
        rom.id,
        [newest.id] if newest else [],
        uses_lanes=supports_lanes(container),
        booted=None,
        lost=newest is None or not archive_path,
    )
    fallback = Restored(archive_path, save_id, save_hash, False, lane)
    return await asyncio.to_thread(launch, archive_path), fallback


async def state_resumed(
    container: ResolvedContainer,
    resume_state: State,
    resume_import: ResumeImport,
    resumed_on_launch: bool,
    state_core: states.StateCore | None,
) -> bool:
    """Whether the picked state is back in the game, pushing it when nothing carried it."""
    if resume_import != "none":
        # The launch's archive carried the state, or there is no other
        # delivery for one that never made it in.
        return resume_import == "imported"
    if container.resumes_from_archive:
        # The pick is the newest capture, which the save archive carries.
        return resumed_on_launch
    return await states.push_resume_state(container, resume_state, state_core)


async def run_launch(
    *,
    container: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    user: User,
    rom: Rom,
    platform: str,
    rom_name: str,
    rom_path: str,
    rom_language: str | None,
    gui_language: str | None,
    archive_path: str | None,
    resume_state: State | None,
    resume_slot: int | None,
    resume_pushed: bool,
    resume_after_launch: bool,
    resume_import: ResumeImport,
    memory_card_synced: bool,
    multiplayer: bool,
    blank_card_id: int | None,
    native_fallback: bool = False,
    start_disc_id: int | None = None,
    booted_disc_id: int | None = None,
    restored_save_id: int | None = None,
    restored_save_hash: str | None = None,
    restored_without_state: bool = False,
    lane: LaneRef | None = None,
) -> None:
    """Start the game, then tell the player's tabs where to find it.

    The claim is already won, so the container stays reserved throughout and a
    failure here is what frees it again.

    Args:
        native_fallback: `archive_path` holds only a default save, so a refusal
            of it boots the newest native archive instead.
        start_disc_id: the disc the player picked to start on, if any.
        booted_disc_id: the disc `rom_path` boots directly, recorded so states
            saved on it remember their disc.
        restored_save_id: the native save archive `archive_path` restores.
        restored_save_hash: that archive's content hash when it was restored.
        restored_without_state: the archive's states stayed off the container.
        lane: where the exit files its save, as `lanes.exit_lane` decided.
    """
    # Nothing beats for the player until the stream is up, so without this the
    # next claimant reads the record as abandoned and tears the container down
    # mid-extraction.
    claim_hold = asyncio.create_task(hold_session_claim(session_key, session))
    phase_watch = asyncio.create_task(
        _watch_launch_phase(container, session_key, session, platform)
    )
    restored = Restored(
        archive_path, restored_save_id, restored_save_hash, restored_without_state, lane
    )

    firmware: webstation.FirmwarePayload | None = None

    def activate(archive: str | None) -> Any:
        return webstation.activate(
            container,
            session_id=str(session["broker_session_id"]),
            user=user,
            emulator=container.emulator,
            rom=rom_body(rom, rom_name, platform, rom_path, rom_language),
            gui_language=gui_language,
            archive_path=archive,
            resume_slot=(
                resume_slot
                if resumes_on_launch(
                    container,
                    resume_pushed or resume_after_launch,
                    resume_import,
                    archive,
                )
                else None
            ),
            memory_card_synced=memory_card_synced,
            multiplayer=multiplayer,
            firmware=firmware,
        )

    try:
        # Wrapped in asyncio.to_thread because urllib is synchronous.
        if container.is_webstation:
            firmware = await asyncio.to_thread(
                webstation.firmware_payload, rom.platform_id, container.library_path
            )
            launch_result, restored = await launch_with_fallback(
                container, user.id, rom, restored, native_fallback, activate
            )
        else:
            launch_result = await asyncio.to_thread(
                commands.launch,
                container,
                rom_path,
                rom_name,
                resume_slot if resume_pushed else None,
            )
    except Exception as exc:
        if isinstance(exc, HTTPException):
            # A deliberate refusal whose detail says what to fix; a traceback
            # would dress it up as a crash.
            log.warning("launch failed, platform=%s: %s", platform, exc.detail)
        else:
            log.exception("launch failed, platform=%s", platform)
        await lifecycle.abort_claim(session_key, session, blank_card_id)
        refused = exc if isinstance(exc, broker.ImportRefusedError) else None
        await push_to_user(
            session.get("user_id"),
            "streaming:launch-failed",
            LaunchFailedPayload(
                platform=platform,
                container=session_key,
                claimed_at=session["claimed_at"],
                detail=failure_detail(exc),
                refusals=refused.refusals if refused else None,
                refusals_truncated=refused.truncated if refused else 0,
            ).model_dump(),
        )
        return
    finally:
        phase_watch.cancel()
        claim_hold.cancel()

    log.info("session claimed, platform=%s rom=%s", platform, rom_name)
    host = container.protocol.stream_url(container.host, launch_result)
    # Only a configured core is worth a word to the player: the broker reports
    # its default's tier on every RetroArch launch.
    core_tier = (
        launch_result.get("core_tier")
        if container.core and isinstance(launch_result, dict)
        else None
    )
    state_core = await asyncio.to_thread(
        states.state_core_for,
        container,
        launch_result if isinstance(launch_result, dict) else None,
    )
    await stamp_launched(
        session_key,
        session,
        host=host,
        core=container.core,
        core_tier=core_tier,
        restored_save_id=restored.save_id,
        restored_save_hash=restored.save_hash,
        restored_without_state=restored.without_state,
        lane=lane_record(restored.lane),
    )
    await lifecycle.publish_session_activity(session_key, session)

    # The webstation broker's deferred load waits for its emulator to report
    # the game running, and holds off further until the state file is there, so
    # this push lands ahead of it even though it runs after activate.
    if resume_after_launch and resume_state is not None:
        resume_pushed = await state_resumed(
            container,
            resume_state,
            resume_import,
            resumes_on_launch(container, True, resume_import, restored.archive_path),
            state_core,
        )

    await push_to_user(
        session.get("user_id"),
        "streaming:launch-ready",
        LaunchReadyPayload(
            platform=platform,
            container=session_key,
            claimed_at=session["claimed_at"],
            host=host,
            resume=resume_pushed if resume_state is not None else None,
            core=container.core,
            core_tier=core_tier,
        ).model_dump(),
    )

    # Hydrate the container with the user's newest stored state in the
    # background, the stream should not wait on file transfers.
    background.spawn_sync_task(
        states.hydrate_states_to_broker(
            user.id,
            rom.id,
            container,
            resume_pushed=resume_pushed,
            state_core=state_core,
        )
    )

    if booted_disc_id is not None:
        await set_session_disc(
            session_key, booted_disc_id, session["broker_session_id"]
        )
        return

    # The launch always starts on the playlist's first disc. A resumed state
    # needs the disc it was captured on, which outranks the player's pick.
    resume_disc_id = (
        resume_state.disc_file_id if resume_pushed and resume_state else None
    )
    disc_id = resume_disc_id if isinstance(resume_disc_id, int) else start_disc_id
    if disc_id is not None:
        background.spawn_sync_task(
            states.restore_session_disc(
                rom.id,
                container,
                session_key,
                file_id=disc_id,
                broker_session_id=session["broker_session_id"],
            )
        )


async def hydrate_saves(
    user_id: int,
    container: ResolvedContainer,
    rom: Rom,
    card: MemoryCard | None,
    save: Save | None = None,
    save_foreign: bool = False,
    resume_state: State | None = None,
    resume_via_import: bool = False,
    lane: LaneRef | None = None,
) -> imports.ImportHydration:
    """Put the player's save data on the container before the game reads it.

    Games read saves at boot, so unlike states this cannot be deferred to a
    background task.

    Args:
        lane: the save channel the player picked, whose snapshot `save` is.
            When it and `save` are both left out, a container that supports
            save channels boots the current snapshot of the newest channel
            it can boot.

    Returns:
        The container path of an uploaded archive (for the protocols that
        restore one as part of the launch), whether `resume_state`, resumed
        via import, made it onto the container, the native archive it
        restores, and where the exit files its save.
    """
    if card is not None:
        # Whole-card sync: hydrate (or wipe to blank) is REQUIRED. If it fails
        # we cannot guarantee the container is isolated from the previous
        # player's card, so abort the claim rather than launch a leaky session.
        try:
            hydrated = await memory_cards.hydrate_card_to_broker(
                user_id, card, container
            )
        except Exception:
            log.exception("memory card hydration failed")
            hydrated = False
        if not hydrated:
            raise HTTPException(
                status_code=502, detail="Could not prepare the memory card"
            )

    if container.is_webstation:
        import_state = resume_state if resume_via_import else None
        # A picked lane with nothing restorable boots with no save, rather than the newest.
        defaulted = save is None and lane is None
        if defaulted:
            save, save_foreign, lane = await asyncio.to_thread(
                saves.default_save, user_id, rom.id, container, resume_state
            )
        # The lane whose snapshot boots, until another archive boots instead.
        booted = lane

        async def exit_lane_for(
            *booted_ids: int | None,
            into: LaneRef | None = None,
            lost: bool = False,
        ) -> LaneRef | None:
            return await asyncio.to_thread(
                exit_lane,
                user_id,
                rom.id,
                [save_id for save_id in booted_ids if save_id is not None],
                uses_lanes=supports_lanes(container),
                booted=into,
                lost=lost,
            )

        # Set when a save meant for this launch never reached the container.
        save_lost = False

        if save_foreign or import_state is not None:
            # A synced memory card is not special-cased: the broker refuses it
            # with memcard_synced_separately.
            try:
                result = await imports.hydrate_import_archive(
                    user_id,
                    rom,
                    container,
                    save=save,
                    save_is_foreign=save_foreign,
                    state=import_state,
                    native_fallback=defaulted,
                    newest_base=booted is None or save is not None,
                )
            except Exception:
                log.exception("import archive hydration failed, continuing launch")
                result = imports.ImportHydration()
            if result.path is not None:
                # A state can upload without the save the launch meant to boot.
                if (save is None and not result.base_lost) or result.save_included:
                    stamped = await exit_lane_for(
                        save.id if save else None,
                        result.restored_save_id,
                        into=booted,
                    )
                else:
                    # The base archive, if one landed, boots in place of the lost save.
                    stamped = await exit_lane_for(
                        result.restored_save_id,
                        lost=result.restored_save_id is None,
                    )
                return result._replace(
                    native_fallback=defaulted and save_foreign and import_state is None,
                    lane=stamped,
                )
            if save_foreign and not defaulted:
                # A picked foreign save has no native side to fall back to, and
                # the blank game it boots must not become the channel's save.
                return imports.ImportHydration(lane=await exit_lane_for(lost=True))
            if save_foreign:
                # The newest save didn't make it in, so the newest archive boots,
                # which belongs to no channel.
                save = None
                booted = None
                save_lost = True
            # Only the foreign part failed, so any native save still hydrates.
        # Restore runs inside activate on this protocol, so hydration only gets
        # the bytes onto the container and names the path activate restores.
        # Still runs under whole-card sync: the archive carries the state the
        # last session ended on, which the card does not.
        # Best-effort: a failed upload just means the container keeps its own.
        try:
            restored = (
                save
                if booted is not None
                else await asyncio.to_thread(
                    saves.restorable_for, user_id, rom.id, container, save
                )
            )
            path = await saves.hydrate_saves_to_webstation(rom.id, container, restored)
            if path is None and defaulted and booted is None and restored is not None:
                # A resumed state's paired archive can be gone from disk.
                newest = await asyncio.to_thread(
                    saves.restorable_for, user_id, rom.id, container, None
                )
                if newest is not None and newest.id != restored.id:
                    restored = newest
                    path = await saves.hydrate_saves_to_webstation(
                        rom.id, container, restored
                    )
            restored_id, restored_hash = saves.restored_ref(restored, path)
            # A save that didn't make it boots a blank game, whose exit must
            # not become the channel's save.
            stamped = await exit_lane_for(
                restored.id if restored else None,
                into=booted,
                lost=not path and (restored is not None or save_lost),
            )
            return imports.ImportHydration(
                path,
                restored_save_id=restored_id,
                restored_save_hash=restored_hash,
                lane=stamped,
            )
        except Exception:
            log.exception("save hydration failed, continuing launch")
            return imports.ImportHydration(lane=await exit_lane_for(lost=True))
    elif card is None:
        # Legacy per-file save sync (containers without memory_card_sync).
        # Best-effort: a failed hydration just means the container keeps its own.
        try:
            await saves.hydrate_saves_to_broker(user_id, rom.id, container)
        except Exception:
            log.exception("save hydration failed, continuing launch")
    return imports.ImportHydration()


class ResumePlan(NamedTuple):
    """How a launch restores the chosen state on the container it claimed."""

    resume_slot: int | None
    # True when the archive the container resumes from lacks the chosen state.
    state_off_archive: bool
    # True when the chosen state goes in the import archive, not a state push.
    via_import: bool


async def plan_resume(
    user_id: int,
    rom: Rom,
    container: ResolvedContainer,
    resume_state: State | None,
    resume_slot: int | None,
    *,
    resume_foreign: bool,
    picked_save: Save | None = None,
    save_foreign: bool = False,
    picked_lane: LaneRef | None = None,
) -> ResumePlan:
    """Decide how the picked state and save reach this container, for a claim or a swap.

    Raises 400 when the container cannot take the chosen state, and 503 when
    the broker cannot be asked about imports.
    """
    # An archive-resume container's newest archive carries only the newest capture,
    # so any other state and save pairing needs the state imported.
    state_off_archive = False
    if (
        resume_state is not None
        and not resume_foreign
        and container.resumes_from_archive
    ):
        own_states = await asyncio.to_thread(
            states.user_states_for_emulator, user_id, rom.id, container.emulator
        )
        # Capture order, since replacing a state's bytes bumps updated_at.
        newest_state = max(own_states, key=lambda s: (s.created_at, s.id), default=None)
        state_off_archive = newest_state is None or newest_state.id != resume_state.id
        if not state_off_archive:
            boot_save: Save | None = None
            boot_foreign = False
            if picked_save is not None:
                boot_save, boot_foreign = picked_save, save_foreign
            elif picked_lane is not None:
                state_off_archive = True
            elif supports_lanes(container):
                default_boot, default_foreign, boot_lane = await asyncio.to_thread(
                    saves.default_save, user_id, rom.id, container
                )
                if boot_lane is not None:
                    boot_save, boot_foreign = default_boot, default_foreign
            if not state_off_archive and boot_save is not None:
                newest_save = (
                    None
                    if boot_foreign
                    else await asyncio.to_thread(
                        saves.newest_restorable, user_id, rom.id, container.emulator
                    )
                )
                state_off_archive = (
                    newest_save is None or newest_save.id != boot_save.id
                )

    # The pre-win checks asked the pool's reference; the won container's own
    # import-spec is what decides, and one answer covers both picks.
    spec = None
    if resume_foreign or state_off_archive or save_foreign:
        # Raises 503 when the broker cannot be asked, since none of these
        # launches can restore the chosen state without its answer.
        spec = await asyncio.to_thread(
            webstation.require_import_spec,
            container,
            container.emulator,
            container.platform,
        )
    import_slot = spec.resume_slot() if spec is not None else None
    refusal = None
    if resume_foreign and import_slot is None:
        refusal = "This container cannot resume the picked state"
    elif save_foreign and (spec is None or not spec.accepts("save")):
        refusal = "This container cannot restore the picked save"
    if refusal is not None:
        raise HTTPException(status_code=400, detail=refusal)
    if resume_foreign:
        resume_slot = import_slot
    via_import = (
        (resume_foreign or state_off_archive)
        and spec is not None
        and spec.accepts("state")
        and spec.state_channel == "archive"
    )
    return ResumePlan(resume_slot, state_off_archive, via_import)


def failure_detail(exc: BaseException) -> str:
    """What to tell the player about a launch that never came up."""
    if isinstance(exc, broker.ImportRefusedError):
        reasons = "; ".join(r.reason for r in exc.refusals)
        return reasons or "The broker refused the picked save or state"
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return "The container could not start the game"


# The player sees nothing until the stream is up, so this is the only progress
# there is.
PHASE_POLL_SECONDS = 3.0


async def _watch_launch_phase(
    container: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    platform: str,
) -> None:
    """Push the broker's extraction phase while a launch is still running.

    Asked once here rather than per watching tab, and only changes are sent.
    """
    if not container.protocol.reports_launch_phase:
        return
    last: str | None = None
    while True:
        await asyncio.sleep(PHASE_POLL_SECONDS)
        phase = await asyncio.to_thread(webstation.launch_phase, container)
        if phase == last:
            continue
        last = phase
        await push_to_user(
            session.get("user_id"),
            "streaming:launch-phase",
            LaunchPhasePayload(
                platform=platform,
                container=session_key,
                claimed_at=session["claimed_at"],
                phase=phase,
            ).model_dump(),
        )
