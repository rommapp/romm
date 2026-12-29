import { defineStore } from "pinia";
import { ref, computed } from "vue";
import type { SnapshotSchema } from "@/__generated__";
import streamingApi from "@/app/islands/streaming/api";
import type {
  LaunchingSession,
  JoinableSession,
  JoinedSession,
  MemoryCardImport,
  SessionStatus,
  StreamingConfig,
  StreamingContainer,
} from "@/app/islands/streaming/api";
import { emulatorKey, emulatorLabelFrom } from "@/app/utils/assets";

export type {
  LaunchingSession,
  AdminStreamingSession,
  JoinableSession,
  JoinedSession,
  MemoryCardImport,
  MemoryCardImportDetail,
  PlatformCapabilities,
  SessionStatus,
  SessionTermination,
  StreamingConfig,
  StreamingContainer,
} from "@/app/islands/streaming/api";

const NO_CAPABILITIES = {
  maxSlots: 0,
  hasAutosave: false,
  autosaveSlot: 0,
  supportsDiscSwap: false,
  hasManualDiscSwap: false,
} as const;

export const BROKER_ARCHIVE_SUFFIX = ".saves.zip";

export type SnapshotBootBlocker =
  "no-save" | "neutral" | "missing" | "not-archive" | "other-emulator";

/** Why a container cannot boot `snapshot`, or null when it can. */
export function snapshotBootBlocker(
  snapshot: SnapshotSchema | null,
  container: {
    emulator: string | null | undefined;
    importsSaves: boolean;
    missingSaveIds: ReadonlySet<number>;
  },
): SnapshotBootBlocker | null {
  // An empty lane boots with no save and files the session's exit on it.
  if (snapshot === null) return null;
  const save = snapshot.save;
  if (!save) return "no-save";
  if (save.format === "neutral") return "neutral";
  if (container.missingSaveIds.has(save.id)) return "missing";
  const isArchive = save.file_name
    .toLowerCase()
    .endsWith(BROKER_ARCHIVE_SUFFIX);
  const containerEmu = emulatorKey(container.emulator);
  if (
    containerEmu &&
    emulatorKey(save.emulator) === containerEmu &&
    isArchive
  ) {
    return null;
  }
  if (container.importsSaves) return null;
  return isArchive ? "other-emulator" : "not-archive";
}

/** Whether a container boots and advances save channels; whole-card containers sync memory cards instead. */
export function supportsLanes(
  container:
    | Pick<StreamingContainer, "supports_save_picker" | "supports_memory_cards">
    | null
    | undefined,
): boolean {
  return !!container?.supports_save_picker && !container.supports_memory_cards;
}

// ── Store ─────────────────────────────────────────────────────────────────────

export const useStreamingStore = defineStore("streaming", () => {
  const config = ref<StreamingConfig>({
    enabled: false,
    containers: [],
    emulator_labels: {},
  });
  // Consumers that must not act on an unresolved config wait on this.
  const configLoaded = ref(false);

  const isEnabled = computed(() => config.value.enabled);

  // ── Actions ────────────────────────────────────────────────────────────────

  /**
   * Returns the streaming container for a given platform slug, or null if
   * streaming is disabled or no container is configured for that platform.
   */
  function containerForPlatform(
    slug: string | null | undefined,
  ): StreamingContainer | null {
    if (!slug || !config.value.enabled) return null;
    const lower = slug.toLowerCase();
    return (
      config.value.containers.find((c) => c.platform.toLowerCase() === lower) ??
      null
    );
  }

  /**
   * What to call the container serving a platform, for any surface that names
   * where a stream runs. Unlabelled containers fall back to the emulator,
   * which the backend always fills in.
   */
  function containerLabelForPlatform(
    slug: string | null | undefined,
  ): string | null {
    const container = containerForPlatform(slug);
    if (!container) return null;
    return container.label || container.emulator || null;
  }

  /** The backend's display name for an emulator id, or else the id as it stands. */
  function emulatorLabel(emulator: string | null | undefined): string {
    return emulatorLabelFrom(config.value.emulator_labels, emulator);
  }

  /**
   * Returns per-platform save-state capabilities for the streaming player UI,
   * sourced from the container config the backend ships in /config (the single
   * source of truth). Platforms with no configured container, or none the
   * backend gives slots to, get an empty capability set (no save-state UI).
   *
   * maxSlots    - number of user-accessible save slots (slot selector range)
   * hasAutosave - whether a dedicated "load autosave" action is available
   * autosaveSlot - the slot index used for autosave (0 when none)
   * supportsDiscSwap - whether the disc can be changed mid-session
   * hasManualDiscSwap - whether the emulator's own UI can change it instead
   */
  function platformCapabilities(slug: string | null | undefined): {
    maxSlots: number;
    hasAutosave: boolean;
    autosaveSlot: number;
    supportsDiscSwap: boolean;
    hasManualDiscSwap: boolean;
  } {
    return containerCapabilities(containerForPlatform(slug));
  }

  /** The same capability set for a container already in hand. */
  function containerCapabilities(
    container: StreamingContainer | null | undefined,
  ): ReturnType<typeof platformCapabilities> {
    const caps = container?.capabilities;
    if (!caps) return { ...NO_CAPABILITIES };
    return {
      maxSlots: caps.max_slots,
      hasAutosave: caps.has_autosave,
      autosaveSlot: caps.autosave_slot,
      supportsDiscSwap: caps.supports_disc_swap ?? false,
      hasManualDiscSwap: caps.has_manual_disc_swap ?? false,
    };
  }

  let configRequest: Promise<void> | null = null;
  // Bumped by reset(), so a reply asked for as the last account is dropped.
  let configGeneration = 0;

  /**
   * Fetch streaming config from the backend, on app load and again when the
   * Stream page mounts. Concurrent callers share the one in-flight request, so
   * an older answer can't land last. If it fails, streaming stays disabled and
   * no buttons appear.
   */
  async function fetchConfig(): Promise<void> {
    if (configRequest) return configRequest;
    const generation = configGeneration;
    const request = (async () => {
      try {
        const { data } = await streamingApi.fetchConfig();
        if (generation !== configGeneration) return;
        config.value = {
          enabled: data.enabled ?? false,
          containers: data.containers ?? [],
          emulator_labels: data.emulator_labels ?? {},
        };
      } catch (err) {
        console.warn("[streaming] Could not fetch config:", err);
      } finally {
        if (generation === configGeneration) {
          configLoaded.value = true;
          configRequest = null;
        }
      }
    })();
    configRequest = request;
    return request;
  }

  /** Forget the config on logout; the next account asks for its own. */
  function reset(): void {
    configGeneration++;
    configRequest = null;
    config.value = { enabled: false, containers: [], emulator_labels: {} };
    configLoaded.value = false;
  }

  /**
   * Claim a streaming session for a ROM. The backend derives the platform,
   * filesystem path, and display name from the ROM id - the client never
   * sends a path.
   * Pass stateId to resume from a specific save state: the backend pushes
   * its file to the broker and the emulator loads it once the game is up.
   * The response's `resume` field reports whether that succeeded.
   * Pass saveId to restore a specific stored save archive, honoured only where
   * `supports_save_picker` is set; without one the state's paired archive is
   * restored, or the newest where it has none.
   * Pass channelId (and optionally snapshotId) to boot a specific save channel
   * instead of a legacy save; saveId is omitted when channelId is set.
   * Pass memoryCardId to hydrate a specific memory card (else the backend
   * picks the user's newest card for the emulator, or auto-creates a blank
   * one). The chosen card is wiped-then-replaced onto the container at claim.
   * Returns the session data (including the container host URL) on success.
   * Throws the raw axios error on failure:
   *   409 session in use - response detail has who/what is playing
   *   404 - ROM or platform container not configured
   *   428 - the container's pre-existing memory card needs a decision;
   *         retry with cardImport set to the user's answer
   *   503 - broker/unreachable
   */
  async function claimSession(
    romId: number,
    stateId?: number,
    saveId?: number,
    memoryCardId?: number,
    cardImport?: MemoryCardImport,
    multiplayer?: boolean,
    discFileId?: number,
    channelId?: string,
    snapshotId?: number,
  ): Promise<LaunchingSession> {
    const { data } = await streamingApi.claimSession(
      romId,
      stateId,
      saveId,
      memoryCardId,
      cardImport,
      multiplayer,
      discFileId,
      channelId,
      snapshotId,
    );
    return data;
  }

  // Populated on demand by surfaces that offer a Join affordance. Kept in the
  // store rather than fetched per component: a virtualised gallery hosts many
  // GameActions instances, and one request each would be a request storm.
  const joinableSessions = ref<JoinableSession[]>([]);
  let joinableRequest: Promise<void> | null = null;
  let joinableFetchedAt = 0;
  // A host can end a session at any time, so the list is only trusted for as
  // long as a user takes to scan a page before acting on it.
  const JOINABLE_MAX_AGE_MS = 30_000;

  /**
   * Refresh the whole-library list of joinable sessions.
   *
   * Whole-library rather than per-ROM: a gallery card offers Join for its own
   * ROM and cannot fetch for itself. Concurrent callers share the one in-flight
   * request, which is also what keeps an older response from landing last and
   * overwriting a newer one. `force` skips the freshness window, for a surface
   * the user is about to act on.
   */
  async function fetchJoinableSessions(force = false): Promise<void> {
    // Streaming is off for this user, so there is nothing to join.
    if (configLoaded.value && !isEnabled.value) return;
    if (joinableRequest) return joinableRequest;
    if (!force && Date.now() - joinableFetchedAt < JOINABLE_MAX_AGE_MS) return;

    joinableRequest = (async () => {
      try {
        const { data } = await streamingApi.listJoinableSessions();
        joinableSessions.value = data.sessions;
      } catch {
        // Best effort, and the last known list stays: a failed refresh says
        // nothing about which sessions are still up, and wiping it would pull
        // the Join affordance off every card the user is looking at.
      } finally {
        joinableFetchedAt = Date.now();
        joinableRequest = null;
      }
    })();
    return joinableRequest;
  }

  /**
   * Drop a session the caller has just found to be gone, so the Join
   * affordance disappears instead of waiting out the freshness window.
   */
  function forgetJoinableSession(romId: number): void {
    joinableSessions.value = joinableSessions.value.filter(
      (s) => s.rom_id !== romId,
    );
  }

  function joinableForRom(
    romId: number | null | undefined,
  ): JoinableSession | null {
    if (romId == null) return null;
    return joinableSessions.value.find((s) => s.rom_id === romId) ?? null;
  }

  /**
   * Ask to join a session someone else opened to other players. Returns the
   * room URL for the joiner's iframe. Unlike claimSession this grants no
   * control of the container: every control route stays with the host.
   */
  async function joinSession(
    platform: string,
    container?: string,
  ): Promise<JoinedSession> {
    const { data } = await streamingApi.joinSession(platform, container);
    return data;
  }

  /**
   * Release the active session when the user leaves the player page.
   * Returns true when the backend acknowledged the release
   * (the local session record is dropped); false when the call
   * failed (the session is still held server-side, so the record is kept so
   * the user can retry instead of being wedged behind their own session).
   * save=false is a player leaving deliberately without saving; it stays on
   * by default so the tab-close path keeps autosaving.
   */
  async function releaseSession(
    platform: string,
    save = true,
    container?: string | null,
    claimedAt?: string | null,
  ): Promise<boolean> {
    if (!platform) return false;
    try {
      await streamingApi.releaseSession(
        platform,
        undefined,
        container,
        save,
        claimedAt,
      );
      return true;
    } catch (err) {
      console.warn("[streaming] Could not release session:", err);
      return false;
    }
  }

  /**
   * Save game state then release the session.
   * wait=true (default): blocks until broker confirms save+kill - use for explicit button press.
   * wait=false: broker fires save+kill in background, returns immediately - use for navigation away.
   * released: the backend gave the container back (it does so even when the
   *   save itself failed), and reports when it could not.
   * saved: the broker confirmed the state save.
   * released=false means the claim may still be live - callers should fall
   * back to releaseSession.
   */
  async function saveAndExit(
    platform: string,
    slot = 0,
    wait = true,
    container?: string | null,
    claimedAt?: string | null,
  ): Promise<{ released: boolean; saved: boolean }> {
    if (!platform) return { released: false, saved: false };
    try {
      const { data } = await streamingApi.saveAndExit(
        platform,
        slot,
        wait,
        container,
        claimedAt,
      );
      const released = data.released ?? true;
      return { released, saved: data.saved ?? false };
    } catch (err) {
      console.warn("[streaming] Could not save-and-exit:", err);
      return { released: false, saved: false };
    }
  }

  /**
   * Refresh the session's liveness stamp so the backend does not treat it as
   * abandoned, and report back whether the session still exists. Called
   * periodically while playing.
   *
   * Returns null when the answer is unknown (network error): the caller must
   * not tear the player down on a transient failure, only on a definite
   * `ended`. Best-effort, never throws.
   */
  async function heartbeatSession(
    platform: string,
    container?: string | null,
    claimedAt?: string | null,
  ): Promise<SessionStatus | null> {
    if (!platform) return null;
    try {
      const { data } = await streamingApi.heartbeatSession(
        platform,
        container,
        claimedAt,
      );
      return data;
    } catch (err) {
      console.warn("[streaming] Could not heartbeat session:", err);
      return null;
    }
  }

  /**
   * Ask whether this platform's session is still ours, without refreshing it.
   * Used on mount and on tab refocus, where a heartbeat would wrongly extend a
   * claim we may no longer hold. Null means unknown, as above.
   */
  async function fetchSessionStatus(
    platform: string,
    claimedAt?: string,
  ): Promise<SessionStatus | null> {
    if (!platform) return null;
    try {
      const { data } = await streamingApi.sessionStatus(platform, claimedAt);
      return data;
    } catch (err) {
      console.warn("[streaming] Could not fetch session status:", err);
      return null;
    }
  }

  /**
   * saveAndExit for the pagehide path. Fire-and-forget via fetch keepalive:
   * the broker save+kill runs server-side to completion even though the page
   * is gone (wait=false; the backend forces a blocking save for card-sync
   * containers anyway). Best-effort, never throws.
   */
  function saveAndExitKeepalive(
    platform: string,
    slot = 0,
    container?: string | null,
    claimedAt?: string | null,
  ): void {
    if (!platform) return;
    // The caller is unloading and cannot await, so the rejection is caught on
    // the promise itself; try/catch here would only see a synchronous throw.
    streamingApi
      .saveAndExitKeepalive(platform, slot, container, claimedAt)
      .catch((err) => {
        console.warn("[streaming] Could not save-and-exit (keepalive):", err);
      });
  }

  /**
   * releaseSession for the pagehide path. Fire-and-forget via fetch
   * keepalive. Best-effort, never throws.
   */
  function releaseSessionKeepalive(
    platform: string,
    container?: string | null,
    claimedAt?: string | null,
  ): void {
    if (!platform) return;
    streamingApi
      .releaseSessionKeepalive(platform, container, claimedAt)
      .catch((err) => {
        console.warn("[streaming] Could not release session (keepalive):", err);
      });
  }

  return {
    config,
    configLoaded,
    isEnabled,
    containerForPlatform,
    containerLabelForPlatform,
    emulatorLabel,
    platformCapabilities,
    containerCapabilities,
    fetchConfig,
    reset,
    claimSession,
    joinableSessions,
    fetchJoinableSessions,
    forgetJoinableSession,
    joinableForRom,
    joinSession,
    releaseSession,
    saveAndExit,
    heartbeatSession,
    fetchSessionStatus,
    saveAndExitKeepalive,
    releaseSessionKeepalive,
  };
});
