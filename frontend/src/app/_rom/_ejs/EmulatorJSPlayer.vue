<script setup lang="ts">
import { storeToRefs } from "pinia";
import { onBeforeUnmount, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave, useRouter } from "vue-router";
import type {
  FirmwareSchema,
  SaveSchema,
  SnapshotSchema,
  StateSchema,
} from "@/__generated__";
import { createRetryBackoff } from "@/app/_rom/Player/saveSync/retryBackoff";
import LoadSaveStateDialog from "@/app/_rom/_ejs/LoadSaveStateDialog.vue";
import {
  applyEjsGlobals,
  buildEjsConfig,
} from "@/app/_rom/_ejs/emulatorJSConfig";
import {
  captureScreenshot,
  dumpSaveFile,
  exitEmulatorOnce,
  heldFor,
  resolveScreenshot,
  bootEmulatorJSSave,
  loadEmulatorJSSave,
  loadEmulatorJSState,
  invalidateEmulatorJSRomCacheIfRenamed,
  installEJSDefaultOptionsTrap,
  createQuickLoadButton,
  createSaveQuitButton,
  createExitEmulationButton,
  labelContextMenuButton,
  createSaveSyncTracker,
  pollSaveFiles,
  toArrayBuffer,
} from "@/app/_rom/_ejs/emulatorJSRuntime";
import { adaptPpssppSaves, ppssppSavesOf } from "@/app/_rom/_ejs/ppssppSaves";
import { useSnackbar, type SnackbarTone } from "@/app/composables/useSnackbar";
import { fetchOpenRooms } from "@/app/islands/netplay/api";
import {
  installNetplayHostAudioTap,
  patchNetplaySocketIo,
} from "@/app/islands/netplay/runtime";
import {
  madeSnapshot,
  sendPushOnUnload,
  sessionTarget,
  SnapshotSession,
  type PushOutcome,
  type SessionFile,
  type SnapshotContent,
} from "@/app/islands/snapshots/session";
import {
  AUTO_STATE_SLOT,
  MANUAL_STATE_SLOT,
} from "@/app/islands/snapshots/utils";
import { ROUTES } from "@/app/plugins/router";
import romApi from "@/app/services/api/rom";
import {
  AUTOSAVE_SLOT,
  saveApi as api,
  sessionSaveFile,
  sessionScreenshotFile,
} from "@/app/services/api/save";
import syncApi from "@/app/services/api/sync";
import pendingAssetStore, {
  claimPendingAsset,
  pendingAssetId,
} from "@/app/services/pending-asset";
import storeAuth from "@/app/stores/auth";
import storeConfig from "@/app/stores/config";
import storeHeartbeat from "@/app/stores/heartbeat";
import storeLanguage from "@/app/stores/language";
import storePlaying from "@/app/stores/playing";
import storeRoms, { type DetailedRom } from "@/app/stores/roms";
import { leaveFullscreen } from "@/app/utils/playerFullscreen";
import { browserDeviceId } from "@/app/utils/saveSync/browserDevice";
import { bytesEqual, saveContentHash } from "@/app/utils/saveSync/hash";
import { userStorage } from "@/lib/composables/useUserLocalStorage";

const authStore = storeAuth();
const romsStore = storeRoms();
const playingStore = storePlaying();
const configStore = storeConfig();
const heartbeatStore = storeHeartbeat();
const languageStore = storeLanguage();
const router = useRouter();
const { t } = useI18n();

const props = defineProps<{
  rom: DetailedRom;
  save: SaveSchema | null;
  state: StateSchema | null;
  bios: FirmwareSchema | null;
  firmware: FirmwareSchema[];
  core: string | null;
  /** The files to boot, or none for the whole rom. */
  fileIds: number[];
  /** Slot for new saves when the loaded save has none; defaults to autosave. */
  saveSlot?: string | null;
  /** The snapshot the session boots, which its writes build on. */
  snapshot?: SnapshotSchema | null;
  /** Load State button label; the shell names the picker it opens. */
  loadStateLabel?: string;
}>();
const emit = defineEmits<{
  /** A save picked mid-game that the core cannot restart into. */
  reloadWithSave: [save: SaveSchema];
  /** Picked in the in-game Load dialog. */
  saveSelected: [save: SaveSchema];
  stateSelected: [state: StateSchema];
}>();
const romRef = ref<DetailedRom>(props.rom);
let loadedSave: SaveSchema | null = props.save;
let bootedSnapshot: SnapshotSchema | null = props.snapshot ?? null;
let session: SnapshotSession | null = null;
let announcedBranch = false;
// This browser's own sync device: the login's device is shared by every
// browser behind one address. Undefined when the account cannot have one.
const deviceIDRef = ref<string | undefined>(undefined);
const deviceReady = (async () => {
  const userId = authStore.user?.id;
  if (userId == null) return;
  try {
    deviceIDRef.value = (await browserDeviceId(userId)) ?? undefined;
  } catch (error) {
    console.error("Registering this browser as a sync device failed", error);
  }
})();
/** The session's writer, made once the core it runs is known. */
function snapshotSession(): SnapshotSession | null {
  if (session) return session;
  const target = sessionTarget({
    rom: romRef.value,
    core: window.EJS_core,
    emulatorVersion: window.EJS_emulator?.ejs_version ?? null,
    snapshot: bootedSnapshot,
    save: loadedSave,
    slot: currentSlot() ?? AUTOSAVE_SLOT,
  });
  session = target ? new SnapshotSession(target, deviceIDRef.value) : null;
  return session;
}
function retargetSession(save: SaveSchema) {
  loadedSave = save;
  bootedSnapshot = null;
  session = null;
}
function saveFileOf(bytes: ArrayBuffer, screenshot?: ArrayBuffer): SessionFile {
  return {
    bytes,
    fileName: sessionSaveFile(
      romRef.value,
      null,
      bytes,
      ppssppSavesOf(window.EJS_emulator?.gameManager) ? "zip" : "srm",
    ).name,
    screenshot,
    screenshotName: screenshot
      ? sessionScreenshotFile(romRef.value, null, screenshot).name
      : undefined,
  };
}
let refreshingAssets: Promise<void> | null = null;
let refreshAgain = false;
let romAssetsStale = false;
/** Re-reads the rom's saves and states for the picker, again for writes landing mid-read. */
function refreshRomAssets(): Promise<void> {
  if (refreshingAssets) {
    refreshAgain = true;
    return refreshingAssets;
  }
  refreshingAssets = (async () => {
    do {
      refreshAgain = false;
      romAssetsStale = false;
      try {
        const { data } = await romApi.getRom({ romId: romRef.value.id });
        romRef.value.user_saves = data.user_saves;
        romRef.value.user_states = data.user_states;
        romRef.value.user_channels = data.user_channels;
        romsStore.update(romRef.value);
      } catch (error) {
        romAssetsStale = true;
        console.error("Re-reading the rom's saves failed", error);
      }
    } while (refreshAgain && !disposed);
  })().finally(() => {
    refreshingAssets = null;
  });
  return refreshingAssets;
}
/** Pushes only mark the assets stale, so the SRAM poll does not refetch the rom on every write. */
function refreshStaleRomAssets() {
  if (romAssetsStale) void refreshRomAssets();
}
function announceBranch(outcome: PushOutcome) {
  if (outcome.kind !== "branched" || announcedBranch) return;
  announcedBranch = true;
  snackbar.warning(
    t(
      outcome.reason === "hardcore"
        ? "play.session-branched-hardcore"
        : "play.session-branched",
      { days: heartbeatStore.value.SAVE_SYNC.SNAPSHOT_BRANCH_LIFETIME_DAYS },
    ),
    { persist: true },
  );
}
/**
 * Sends `content` through the session, holding nothing itself.
 *
 * Returns:
 *   The push outcome, as the channel's current or as a branch, or null when
 *   the push failed.
 */
async function sendContent(
  content: SnapshotContent,
): Promise<PushOutcome | null> {
  const writer = snapshotSession();
  if (!writer || !heartbeatStore.connected) return null;
  try {
    const outcome = await writer.push(content);
    announceBranch(outcome);
    romAssetsStale = true;
    return outcome;
  } catch (error) {
    console.error("Snapshot push failed", error);
    return null;
  }
}
// Bytes the server already holds, so forced writes can skip an unchanged SRAM.
const saveTracker = createSaveSyncTracker();
function baselineSaveTrackerFromEmulator() {
  saveTracker.baseline(dumpSaveFile());
}
// Writes run one at a time so two cannot both open a version. A restore bumps
// the generation, voiding writes queued before it, and gates new ones.
let saveWrite: Promise<unknown> = Promise.resolve();
let saveGeneration = 0;
let saveLoading = false;
// The bytes of the write on the wire, for the unload path to leave alone.
let inFlightSave: Uint8Array | null = null;
function queueSaveWork<T>(work: () => Promise<T>): Promise<T> {
  const job = saveWrite.then(work);
  saveWrite = job.catch(() => undefined);
  return job;
}
// Progress the server has not taken yet, kept in the browser with the frame
// from when the game wrote it, so a later retry pictures that moment.
let pendingSave: SessionFile | null = null;
// A private window keeps nothing, and a notice must not promise it did.
let pendingSaveKept = false;
// Only a save held since the last restore may be dropped; an older one is still owed.
let pendingSaveGeneration = -1;
// One row per session: a save an earlier session never got through still owes
// the server its own version, so this must not write over it.
const pendingSaveId = pendingAssetId(romRef.value.id);
const releasePendingSave = claimPendingAsset(pendingSaveId);
function currentSlot(): string | undefined {
  return loadedSave?.slot || props.saveSlot || undefined;
}
/**
 * Keeps `content` in the browser until the server takes it.
 *
 * Returns:
 *   Whether it was kept, which takes a channel to push it into later.
 */
async function holdForLater(
  id: string,
  kind: "save" | "state",
  content: SnapshotContent,
): Promise<boolean> {
  const writer = snapshotSession();
  if (!writer) return false;
  return pendingAssetStore.write({
    id,
    kind,
    romId: romRef.value.id,
    romName: romRef.value.name ?? romRef.value.fs_name_no_ext,
    cover: romRef.value.path_cover_small,
    held: writer.hold(content),
    capturedAt: Date.now(),
  });
}
async function rememberPendingSave(save: SessionFile) {
  pendingSave = save;
  pendingSaveGeneration = saveGeneration;
  // The unload path reads this during the write, so the old save's hold
  // can't vouch for the new one.
  pendingSaveKept = false;
  pendingSaveKept = await holdForLater(pendingSaveId, "save", {
    kind: "save",
    save,
  });
}
async function forgetPendingSave() {
  pendingSave = null;
  pendingSaveKept = false;
  await pendingAssetStore.clear(pendingSaveId);
}
// The tick re-offers a failed save every pass: each save the game writes is
// announced once, not every retry of it.
let heldBackSave: Uint8Array | null = null;
function announceSaveHeldBack(saveFile: Uint8Array) {
  heldBackSave = saveFile;
  announceHeldBack("save", pendingSaveKept);
}
const HELD_BACK_MESSAGE = {
  save: { kept: "play.save-kept-for-later", lost: "play.save-not-kept" },
  state: { kept: "play.state-kept-for-later", lost: "play.state-not-kept" },
} as const;
// Kept, it syncs on a later pass; not kept, it is lost once the game closes.
function announceHeldBack(kind: "save" | "state", kept: boolean) {
  displayMessage(t(HELD_BACK_MESSAGE[kind][kept ? "kept" : "lost"]), {
    duration: kept ? 4000 : 6000,
    tone: kept ? "warning" : "error",
    icon: kept ? "mdi-cloud-clock-outline" : "mdi-cloud-off-outline",
  });
}
/** Tries to keep an unsent save and its screenshot in the browser. */
function holdSave(
  saveFile: Uint8Array,
  screenshotFile: ArrayBuffer | undefined,
  generation = saveGeneration,
): Promise<void> {
  return queueSaveWork(async () => {
    // The session keeps the device id it was created with, so registration comes first.
    await deviceReady;
    // Bytes already held keep the frame from when the game wrote them.
    if (generation !== saveGeneration || heldFor(pendingSave, saveFile)) return;
    await rememberPendingSave(
      saveFileOf(toArrayBuffer(saveFile), screenshotFile),
    );
  });
}
let forgettingSuperseded = false;
/** Drops a held save once the SRAM is back on bytes the server holds. */
function forgetSupersededSave(saveFile: Uint8Array) {
  const generation = saveGeneration;
  if (forgettingSuperseded || pendingSaveGeneration !== generation) return;
  forgettingSuperseded = true;
  void queueSaveWork(async () => {
    if (
      pendingSave &&
      generation === saveGeneration &&
      pendingSaveGeneration === generation &&
      !saveTracker.hasChanges(saveFile)
    ) {
      await forgetPendingSave();
    }
  })
    .catch(() => undefined)
    .finally(() => {
      forgettingSuperseded = false;
    });
}
function writeSave(
  file: { saveFile: ArrayBuffer; screenshotFile?: ArrayBuffer | undefined },
  generation = saveGeneration,
): Promise<PushOutcome | null> {
  if (saveLoading) return Promise.resolve(null);
  return queueSaveWork(async () => {
    await deviceReady;
    if (generation !== saveGeneration) return null;
    const bytes = new Uint8Array(file.saveFile);
    inFlightSave = bytes;
    try {
      // Held before the attempt and dropped once taken, so no path uploads
      // without a copy; held bytes keep their frame and are not written again.
      const held = heldFor(pendingSave, bytes);
      const screenshotFile = held?.screenshot ?? file.screenshotFile;
      const save = saveFileOf(file.saveFile, screenshotFile);
      if (!held || held.screenshot !== screenshotFile) {
        await rememberPendingSave(save);
      }
      // Nothing gets through while the server is down; the held bytes go once
      // it is back.
      const written = await sendContent({ kind: "save", save });
      if (written && generation === saveGeneration) {
        saveTracker.markUploaded(bytes);
      }
      if (written) await forgetPendingSave();
      return written;
    } finally {
      inFlightSave = null;
    }
  });
}
async function writeSaveIfChanged(file: {
  saveFile: ArrayBuffer;
  screenshotFile?: ArrayBuffer | undefined;
}): Promise<boolean> {
  const generation = saveGeneration;
  await saveWrite;
  if (saveTracker.isUploaded(new Uint8Array(file.saveFile))) return true;
  return (await writeSave(file, generation)) !== null;
}
/**
 * Writes a state into `slot` of the session's core, with the SRAM beside it
 * when the parent holds another. Held in the browser until the server takes it.
 */
async function writeState({
  slot,
  stateFile,
  screenshotFile,
  saveFile,
}: {
  slot: string;
  stateFile: ArrayBuffer;
  screenshotFile?: ArrayBuffer | undefined;
  saveFile: Uint8Array | null;
}): Promise<{ written: boolean; kept: boolean }> {
  // A zero-length buffer is a torn read from a running threaded core, which
  // must never replace a good state.
  if (!stateFile.byteLength) {
    console.error("Refusing to upload empty state file");
    return { written: false, kept: false };
  }
  await saveWrite;
  await deviceReady;
  const sram = saveFile?.byteLength ? toArrayBuffer(saveFile) : null;
  const content: SnapshotContent = {
    kind: "state",
    slot,
    state: {
      bytes: stateFile,
      fileName: `${romRef.value.fs_name_no_ext.trim()}.state`,
      screenshot: screenshotFile,
      screenshotName: screenshotFile
        ? sessionScreenshotFile(romRef.value, null, screenshotFile).name
        : undefined,
    },
    save: sram ? saveFileOf(sram) : null,
  };
  const pendingId = pendingAssetId(romRef.value.id);
  const kept = await holdForLater(pendingId, "state", content);
  const written = (await sendContent(content)) !== null;
  if (!written) return { written, kept };
  await pendingAssetStore.clear(pendingId);
  if (saveFile?.byteLength) {
    saveTracker.markUploaded(saveFile);
    // The state push carried this SRAM, so the copy held on the older base needn't sync.
    if (heldFor(pendingSave, saveFile)) await forgetPendingSave();
  }
  return { written, kept: false };
}
// A state restores the machine mid-scene: its frames, sound and SRAM on the way
// there are not the moment the player picked, so all three are held back.
const applyingState = ref(false);
let restoreVolume: (() => void) | null = null;
function holdBackUntilStateApplied() {
  applyingState.value = true;
  saveLoading = true;
  saveGeneration += 1;
  const emulator = window.EJS_emulator;
  if (restoreVolume || typeof emulator?.setVolume !== "function") return;
  const { volume, muted } = emulator;
  emulator.setVolume(0);
  restoreVolume = () => {
    emulator.setVolume(muted ? 0 : volume);
    // setVolume persists the settings itself, in an order the EmulatorJS build
    // decides, so the player's own level and mute are written back last.
    emulator.volume = volume;
    emulator.muted = muted;
    emulator.saveSettings?.();
  };
}
function stateApplied() {
  applyingState.value = false;
  saveLoading = false;
  restoreVolume?.();
  restoreVolume = null;
}
const { playing, fullScreen } = storeToRefs(playingStore);
const { selectedLanguage } = storeToRefs(languageStore);

invalidateEmulatorJSRomCacheIfRenamed(romRef.value);
applyEjsGlobals(
  buildEjsConfig({
    rom: romRef.value,
    core: props.core,
    fileIds: props.fileIds,
    bios: props.bios,
    firmware: props.firmware,
    loadStateLabel: props.loadStateLabel,
    emulation: heartbeatStore.value.EMULATION,
    config: configStore.config,
    coreOptions: (core) => configStore.getEJSCoreOptions(core),
    touchScreen: navigator.maxTouchPoints > 0,
    controls: configStore.getEJSControls(props.core),
    locale: selectedLanguage.value.value,
    origin: window.location.origin,
    backgroundColor: getComputedStyle(document.documentElement).backgroundColor,
    t,
  }),
);
const { EJS_NETPLAY_ENABLED, EJS_ENABLE_AUTO_SAVE_SYNC } = configStore.config;

installEJSDefaultOptionsTrap();
const patchNetplayHostAudio = EJS_NETPLAY_ENABLED
  ? installNetplayHostAudioTap()
  : null;

onMounted(() => {
  window.scrollTo(0, 0);
  // Registered before EmulatorJS binds its own unload handler, so the
  // unsynced-save check runs first.
  window.addEventListener("beforeunload", onBeforeUnload);
  window.addEventListener("pagehide", onPageHide);
  if (props.bios) {
    userStorage.setItem(
      `player:${romRef.value.platform_slug}:bios_id`,
      props.bios.id.toString(),
    );
  } else {
    userStorage.removeItem(`player:${romRef.value.platform_slug}:bios_id`);
  }

  if (props.core) {
    // Remember the core per-game, and per-platform as the fallback default
    userStorage.setItem(`player:${romRef.value.id}:core`, props.core);
    userStorage.setItem(
      `player:${romRef.value.platform_slug}:core`,
      props.core,
    );
  } else {
    userStorage.removeItem(`player:${romRef.value.id}:core`);
    userStorage.removeItem(`player:${romRef.value.platform_slug}:core`);
  }

  if (props.fileIds.length === 1) {
    userStorage.setItem(
      `player:${romRef.value.id}:disc`,
      props.fileIds[0]!.toString(),
    );
  } else {
    userStorage.removeItem(`player:${romRef.value.id}:disc`);
  }
});
const loadDialog = ref<InstanceType<typeof LoadSaveStateDialog> | null>(null);
function onSavePicked(save: SaveSchema) {
  emit("saveSelected", save);
  void switchSave(save);
}
function onStatePicked(state: StateSchema) {
  emit("stateSelected", state);
  void loadState(state);
}

onBeforeUnmount(() => {
  disposed = true;
  window.removeEventListener("beforeunload", onBeforeUnload);
  window.removeEventListener("pagehide", onPageHide);
  uninstallAutoSaveSync();
  refreshStaleRomAssets();
  exitEmulatorOnce();
  releasePendingSave();
  fullScreen.value = false;
  playing.value = false;
});

// The app's own toast host, which stacks: two notices raised together read as two.
const snackbar = useSnackbar();
function displayMessage(
  message: string,
  {
    duration,
    tone = "info",
    icon,
  }: {
    duration: number;
    tone?: SnackbarTone;
    icon?: string;
  },
) {
  snackbar.show(tone, message, { icon, timeout: duration });
}

/**
 * Polls until the core is up: heavy cores boot slowly, and a state applied too
 * early leaves a black screen.
 */
async function waitForGameManager(timeoutMs = 5000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const gameManager = window.EJS_emulator?.gameManager;
    if (gameManager?.FS && gameManager.getSaveFilePath) return true;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return false;
}

// Settle window around applying a state: cores need a few frames rendered
// before loadState takes cleanly, and RetroArch applies it off its task queue.
const STATE_APPLY_SETTLE_MS = 500;

/** EmulatorJS has no `off`, so this tells the still-subscribed tick handler the component owns it. */
let autoSaveSyncEmulator: object | null = null;
let stopSavePolling: (() => void) | null = null;
// The boot path awaits before installing, so it may land after unmount.
let disposed = false;
const retryBackoff = createRetryBackoff();
// Back from an outage, the held save goes on the next tick, not after a wait.
watch(
  () => heartbeatStore.connected,
  (connected) => connected && retryBackoff.reset(),
);
function installAutoSaveSync() {
  const emulator = window.EJS_emulator;
  if (disposed || !emulator?.gameManager) return;
  if (autoSaveSyncEmulator === emulator) return;
  autoSaveSyncEmulator = emulator;
  let uploading = false;
  emulator.on("saveSaveFiles", async (saveFile: Uint8Array | null) => {
    if (
      autoSaveSyncEmulator !== emulator ||
      uploading ||
      saveLoading ||
      !saveFile?.byteLength
    )
      return;
    const tick = saveTracker.offer(saveFile, performance.now());
    if (tick === "idle") {
      if (pendingSave && !saveTracker.hasChanges(saveFile)) {
        forgetSupersededSave(saveFile);
      }
      return;
    }
    const generation = saveGeneration;
    // Down, the write makes no request, so only a server that answered with a
    // failure has anything to back off from.
    const online = heartbeatStore.connected;
    if (tick === "upload" && online && !retryBackoff.ready()) return;
    uploading = true;
    try {
      // The capture needs the game running, so it happens here, once per save:
      // a retry keeps the frame from when the game wrote the bytes.
      const screenshotFile = heldFor(pendingSave, saveFile)
        ? undefined
        : await captureScreenshot();
      if (tick === "hold") {
        await holdSave(saveFile, screenshotFile, generation);
        return;
      }
      const outcome = await writeSave(
        { saveFile: toArrayBuffer(saveFile), screenshotFile },
        generation,
      );
      if (outcome) {
        retryBackoff.reset();
        heldBackSave = null;
        if (madeSnapshot(outcome)) {
          displayMessage(t("play.save-synced"), {
            duration: 3000,
            tone: "success",
            icon: "mdi-cloud-sync",
          });
        }
        return;
      }
      if (online) retryBackoff.failed();
      // A write voided by a restore holds nothing back, so there is nothing to
      // promise for it either.
      if (
        heldFor(pendingSave, saveFile) &&
        !bytesEqual(saveFile, heldBackSave)
      ) {
        announceSaveHeldBack(saveFile);
      }
    } catch (error) {
      console.error("Periodic save sync failed", error);
    } finally {
      uploading = false;
    }
  });
  stopSavePolling = pollSaveFiles(emulator);
}
function uninstallAutoSaveSync() {
  autoSaveSyncEmulator = null;
  stopSavePolling?.();
  stopSavePolling = null;
}
/** The emulator auto-sync watches, when it is still the running one. */
function autoSyncedEmulator() {
  const emulator = window.EJS_emulator;
  return autoSaveSyncEmulator && autoSaveSyncEmulator === emulator
    ? emulator
    : null;
}
/** The core's SRAM when it holds bytes the server lacks. */
function unsyncedSave(
  emulator: typeof window.EJS_emulator,
  flush?: boolean,
): Uint8Array | null {
  const saveFile: Uint8Array | null = emulator.gameManager.getSaveFile(flush);
  return saveFile?.byteLength && saveTracker.hasChanges(saveFile)
    ? saveFile
    : null;
}
// A save written right before Quit or a back navigation has not had its two
// ticks yet, so leaving the player uploads whatever the server lacks.
async function flushPendingSave() {
  const emulator = autoSyncedEmulator();
  if (!emulator) return;
  uninstallAutoSaveSync();
  // A save the tick has not held yet takes its frame now, while the game still
  // runs; bytes the tick already held keep the one taken when it wrote them.
  const unsynced = unsyncedSave(emulator, false);
  const screenshotFile =
    unsynced && !heldFor(pendingSave, unsynced)
      ? await captureScreenshot()
      : undefined;
  emulator.pause();
  await new Promise((resolve) => setTimeout(resolve, 50));
  const saveFile = unsyncedSave(emulator);
  if (!saveFile) return;
  try {
    await writeSave({ saveFile: toArrayBuffer(saveFile), screenshotFile });
  } catch (error) {
    console.error("Save sync on exit failed", error);
  }
}
onBeforeRouteLeave(async () => {
  await flushPendingSave();
  // The unmount reloads the page.
  await leaveFullscreen();
});
// A v2 shell that leaves by replacing the document aborts the navigation, so
// the guard above never runs and the flush has to be asked for. Idempotent.
defineExpose({ flushPendingSave });
/**
 * An unsynced save goes out on `pagehide` via keepalive (64 KB cap).
 * `beforeunload` prompts first, the only way to keep a bigger one.
 */
let unloadSave: Uint8Array | null = null;
function onBeforeUnload(event: BeforeUnloadEvent) {
  // A close cancelled earlier leaves the bytes it captured behind.
  unloadSave = null;
  const emulator = autoSyncedEmulator();
  if (!emulator || saveLoading) return;
  const saveFile = unsyncedSave(emulator);
  if (!saveFile) return;
  unloadSave = saveFile;
  // The browser already holds these bytes and syncs them on the next visit,
  // so the tab can close without a prompt.
  if (pendingSaveKept && heldFor(pendingSave, saveFile)) return;
  // EmulatorJS tears the core down on this event, and a cancelled close has
  // to keep the game running.
  event.stopImmediatePropagation();
  // preventDefault covers the current spec, returnValue the older browsers.
  event.preventDefault();
  event.returnValue = "";
}
function onPageHide() {
  if (!unloadSave || !saveTracker.hasChanges(unloadSave)) return;
  // These bytes are already on the wire: a second POST would only open a
  // duplicate version.
  if (inFlightSave && bytesEqual(inFlightSave, unloadSave)) return;
  const push = snapshotSession()?.build({
    kind: "save",
    save: saveFileOf(toArrayBuffer(unloadSave)),
  });
  if (push) sendPushOnUnload(push);
}

// Saves management
// Resolves whether this pick reached the core: a later pick, a state load or
// leaving the player voids a download still in flight.
async function loadSave(
  save: SaveSchema,
  apply: (bytes: Uint8Array) => void = loadEmulatorJSSave,
): Promise<boolean> {
  const generation = ++saveGeneration;
  saveLoading = true;

  try {
    await deviceReady;
    const deviceId = deviceIDRef.value;
    const { data } = await api.get(save.download_path.replace("/api", ""), {
      responseType: "arraybuffer",
      params: { device_id: deviceId },
    });
    if (disposed || generation !== saveGeneration) return false;
    const bytes = new Uint8Array(data);
    apply(bytes);
    if (deviceId) {
      void syncApi
        .confirmDownloaded({
          saveId: save.id,
          deviceId,
          contentHash: saveContentHash(bytes),
        })
        .catch((error: unknown) => {
          console.error("Confirming the loaded save failed", error);
        });
    }
    // Writes follow the picked save only once its bytes are in the core.
    if (save.id !== loadedSave?.id) retargetSession(save);
    saveTracker.seed(bytes);
    displayMessage(t("play.save-loaded"), {
      duration: 3000,
      icon: "mdi-cloud-download-outline",
    });
    return true;
  } finally {
    if (generation === saveGeneration) saveLoading = false;
  }
}

// Progress the tick has not taken yet belongs to the save being left, so it
// goes out (or is held) before a save switch or a state replaces the SRAM.
async function uploadUnsyncedSave() {
  const emulator = autoSyncedEmulator();
  const saveFile = emulator ? unsyncedSave(emulator) : null;
  if (!saveFile) return;
  const screenshotFile = heldFor(pendingSave, saveFile)
    ? undefined
    : await captureScreenshot();
  try {
    await writeSave({ saveFile: toArrayBuffer(saveFile), screenshotFile });
  } catch (error) {
    console.error("Save sync before replacing the SRAM failed", error);
  }
}

// The game reads its SRAM as it boots, so a save picked mid-game restarts it.
// A PPSSPP restart leaves a black screen, so that core reloads the player.
async function switchSave(save: SaveSchema) {
  if (ppssppSavesOf(window.EJS_emulator?.gameManager)) {
    emit("reloadWithSave", save);
    return;
  }
  await uploadUnsyncedSave();
  try {
    if (!(await loadSave(save))) return;
  } catch (error) {
    console.error("Loading the picked save failed", error);
    displayMessage(t("play.load-save-failed"), {
      duration: 4000,
      tone: "error",
      icon: "mdi-cloud-off-outline",
    });
    return;
  }
  window.EJS_emulator.gameManager.restart();
}

// Sync save, offered when auto-sync is off: the tick's upload, on demand.
async function syncSaveOnDemand({
  save: saveFile,
  screenshot: emulatorScreenshot,
}: {
  save: ArrayBuffer;
  screenshot: ArrayBuffer;
}) {
  if (!saveFile?.byteLength) {
    displayMessage(t("play.save-data-none"), { duration: 3000 });
    return;
  }
  const screenshotFile = await resolveScreenshot(emulatorScreenshot);
  const synced = await writeSaveIfChanged({ saveFile, screenshotFile });
  if (synced) {
    displayMessage(t("play.save-synced"), {
      duration: 4000,
      tone: "success",
      icon: "mdi-cloud-sync",
    });
  } else if (heldFor(pendingSave, new Uint8Array(saveFile))) {
    announceHeldBack("save", pendingSaveKept);
  }
}
window.EJS_onSaveSave = (args) => void syncSaveOnDemand(args);

// States management
// Every way a state arrives goes through here: the SRAM it restores becomes the
// new baseline rather than progress the player made.
async function applyState(state: Uint8Array) {
  holdBackUntilStateApplied();
  try {
    loadEmulatorJSState(state);
    await new Promise((resolve) => setTimeout(resolve, STATE_APPLY_SETTLE_MS));
    baselineSaveTrackerFromEmulator();
  } finally {
    stateApplied();
  }
}

async function loadState(state: StateSchema) {
  await uploadUnsyncedSave();
  // Raised before the download, since the picker resumes the game meanwhile.
  holdBackUntilStateApplied();
  try {
    const { data } = await api.get(state.download_path.replace("/api", ""), {
      responseType: "arraybuffer",
    });
    await applyState(new Uint8Array(data));
    displayMessage(t("play.state-loaded"), {
      duration: 3000,
      icon: "mdi-cloud-download-outline",
    });
  } finally {
    stateApplied();
  }
}

window.EJS_onLoadState = function () {
  window.EJS_emulator.pause();
  window.EJS_emulator.toggleFullscreen(false);
  refreshStaleRomAssets();
  loadDialog.value?.open(romRef.value);
};

async function saveStateFromMenu({
  state: stateFile,
  screenshot: emulatorScreenshot,
}: {
  state: ArrayBuffer;
  screenshot?: ArrayBuffer;
}) {
  const screenshotFile = await resolveScreenshot(emulatorScreenshot);
  const { written, kept } = await writeState({
    slot: MANUAL_STATE_SLOT,
    stateFile,
    screenshotFile,
    saveFile: dumpSaveFile(),
  });
  window.EJS_emulator.storage.states.put(
    window.EJS_emulator.getBaseFileName() + ".state",
    stateFile,
  );

  if (written) {
    displayMessage(t("play.state-synced"), {
      duration: 4000,
      tone: "success",
      icon: "mdi-cloud-sync",
    });
  } else {
    announceHeldBack("state", kept);
  }
}
window.EJS_onSaveState = (args) => void saveStateFromMenu(args);

window.EJS_onGameStart = () => {
  // EmulatorJS' own notices (its browser save-state slots) go through the
  // same host, so nothing of ours is overwritten by one of theirs.
  const emulator = window.EJS_emulator;
  if (emulator) {
    emulator.displayMessage = (text: string, duration?: number) =>
      displayMessage(text, { duration: duration ?? 3000 });
  }

  if (props.state) holdBackUntilStateApplied();
  // While the game runs every key goes to it, "/" included. Set here so every
  // entry point turns global hotkeys off.
  playing.value = true;

  // Install netplay overrides synchronously, before any await below, so they
  // are in place before room polling or a Create/Join action can start.
  const netplay = window.EJS_emulator?.netplay;
  if (netplay) {
    // EmulatorJS only prompts for a player name when netplay.name is unset,
    // so presetting it adopts the RomM account username automatically.
    if (!netplay.name && authStore.user?.username) {
      netplay.name = authStore.user.username;
    }
    netplay.getOpenRooms = () => fetchOpenRooms(window.EJS_gameID);
    patchNetplayHostAudio?.(netplay);
  }

  patchNetplaySocketIo();

  void (async () => {
    const ready = await waitForGameManager();
    if (!ready) {
      console.warn("Game manager not ready for save/state injection");
      stateApplied();
    } else {
      adaptPpssppSaves(window.EJS_emulator, romRef.value);
      // A state restores the whole machine, SRAM included, so a save applied
      // alongside it would be discarded: the state wins when both are set.
      if (props.state) {
        await new Promise((resolve) =>
          setTimeout(resolve, STATE_APPLY_SETTLE_MS),
        );
        await loadState(props.state);
      } else if (props.save) {
        await loadSave(props.save, bootEmulatorJSSave);
      } else {
        baselineSaveTrackerFromEmulator();
      }
      if (EJS_ENABLE_AUTO_SAVE_SYNC) {
        try {
          installAutoSaveSync();
        } catch (error) {
          console.error("Failed to enable periodic save sync", error);
        }
      }
    }

    if (window.EJS_emulator) {
      window.EJS_emulator.settings = {
        ...window.EJS_emulator.settings,
        "save-state-location": "browser",
      };
    }
  })();

  labelContextMenuButton(t("play.context-menu"));

  const quickLoad = createQuickLoadButton(t("play.load-latest-state"));
  quickLoad.addEventListener("click", () => {
    if (
      window.EJS_emulator.settings["save-state-location"] === "browser" &&
      window.EJS_emulator.saveInBrowserSupported()
    ) {
      window.EJS_emulator.storage.states
        .get(window.EJS_emulator.getBaseFileName() + ".state")
        .then(async (e: Uint8Array) => {
          await uploadUnsyncedSave();
          await applyState(e);
          displayMessage(t("play.quick-state-loaded"), {
            duration: 3000,
            icon: "mdi-flash",
          });
        });
    }
  });

  const exitEmulation = createExitEmulationButton(t("play.quit"));
  exitEmulation.addEventListener("click", () => void quitAfterFlush());

  const saveAndQuitButton = createSaveQuitButton(t("play.save-and-quit"));
  saveAndQuitButton.addEventListener("click", () => void saveAndQuit());
};

async function quitAfterFlush() {
  if (!romRef.value || !window.EJS_emulator) return immediateExit();
  await flushPendingSave();
  romsStore.update(romRef.value);
  immediateExit();
}

async function saveAndQuit() {
  uninstallAutoSaveSync();
  if (!romRef.value || !window.EJS_emulator) return immediateExit();

  // Capture first (EmulatorJS reads the live canvas), then pause: a running
  // threaded core (SNES, N64) tears the state it serializes.
  const screenshotFile = await captureScreenshot();
  window.EJS_emulator.pause();
  await new Promise((resolve) => setTimeout(resolve, 50));

  const stateFile = window.EJS_emulator.gameManager.getState();
  // Null for a game without SRAM, which has no save to write at all.
  const saveFile: Uint8Array | null =
    window.EJS_emulator.gameManager.getSaveFile();

  const { written } = await writeState({
    slot: AUTO_STATE_SLOT,
    stateFile,
    screenshotFile,
    saveFile,
  });
  if (written && saveFile?.byteLength) await forgetPendingSave();

  await refreshingAssets;
  immediateExit();
}

function immediateExit() {
  // Play-session recording is owned by the v2 player shell (usePlaySession);
  // this only returns to the game details view.
  router
    .push({ name: ROUTES.ROM, params: { rom: romRef.value.id } })
    .catch((error) => {
      console.error("Error navigating to console rom", error);
    });
}

onUnmounted(() => {
  // Force full reload to reset COEP/COOP, so cross-origin isolation is turned off.
  window.location.reload();
});
</script>

<template>
  <div id="game" />
  <div v-if="applyingState" class="ejs-state-cover" aria-hidden="true" />
  <LoadSaveStateDialog
    ref="loadDialog"
    @save-selected="onSavePicked"
    @state-selected="onStatePicked"
  />
</template>

<style>
/* Up until a state has been applied: the core has to render frames for the
   load to take, and they picture a scene the player did not ask for. */
.ejs-state-cover {
  position: fixed;
  inset: 0;
  z-index: 30;
  pointer-events: none;
  background: black;
}

#game .ejs_cheat_code {
  background-color: white;
}

#game .ejs_settings_transition {
  height: fit-content;
}

#game .ejs_game_background {
  background-size: 40%;
}

/* Hide the exit button */
#game .ejs_menu_bar .ejs_menu_button:nth-child(-1) {
  display: none;
}
</style>
