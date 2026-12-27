<script setup lang="ts">
import { useEventListener } from "@vueuse/core";
import {
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave } from "vue-router";
import PlayerShell from "@/components/Player/PlayerShell.vue";
import { useConfirm } from "@/composables/useConfirm";
import { useDeviceSaveSync } from "@/composables/useDeviceSaveSync";
import { useFullscreenPref } from "@/composables/useFullscreenPref";
import { useIsAlive } from "@/composables/useIsAlive";
import {
  hasSharedArrayBuffer,
  isRelaunchMarker,
  useIsolatedLaunch,
} from "@/composables/useIsolatedLaunch";
import { usePlaySession } from "@/composables/usePlaySession";
import { usePlayerExit } from "@/composables/usePlayerExit";
import { usePlayerFullscreen } from "@/composables/usePlayerFullscreen";
import { usePlayerHero } from "@/composables/usePlayerHero";
import { useSnackbar } from "@/composables/useSnackbar";
import { usePlayingWhile } from "@/composables/useStageActive";
import { useUnloadGuard } from "@/composables/useUnloadGuard";
import { RSwitch } from "@/lib";
import romApi from "@/services/api/rom";
import { AUTOSAVE_SLOT } from "@/services/api/save";
import storeAuth from "@/stores/auth";
import type { DetailedRom } from "@/stores/roms";
import { getDownloadPath, jsDosBundleFileIds } from "@/utils";
import { focusFromInput } from "@/utils/autofocus";
import {
  JSDOS_ALLOW,
  JSDOS_SANDBOX,
  jsDosDocument,
  startJsDos,
  type JsDosLaunch,
  type JsDosPlayer,
} from "./jsDosFrame";
import { loadJsDosRuntime, type JsDosRuntime } from "./jsDosRuntime";
import {
  forgetLegacyChanges,
  jsDosChangesKey,
  openBundle,
  readJsDosSettings,
  readLegacyChanges,
  writeJsDosSetting,
} from "./jsDosStorage";

const { t } = useI18n();
const authStore = storeAuth();
const { fullscreenOnPlay } = useFullscreenPref();
const playSession = usePlaySession();
const snackbar = useSnackbar();
const confirm = useConfirm();
const alive = useIsAlive();
const exit = usePlayerExit();

const rom = shallowRef<DetailedRom | null>(null);
const gameRunning = ref(false);
usePlayingWhile(gameRunning);
const quitting = ref(false);
const preparing = ref(false);
const frame = ref<HTMLIFrameElement | null>(null);
// Set once at launch: a new value would reload the frame and lose the game.
const frameDocument = ref("");
const {
  isFullscreen,
  enter: enterFullscreen,
  exit: exitFullscreen,
} = usePlayerFullscreen(frame);

let launch: JsDosLaunch | null = null;
let changes: Uint8Array | null = null;
let dos: JsDosPlayer | null = null;
const saveSync = useDeviceSaveSync({ emulator: "jsdos" });

const { romId, heroRom, title, platformLabel } = usePlayerHero(rom);

// The DOSBox-X backend is a threaded build, so it needs SharedArrayBuffer.
const {
  intent: relaunched,
  relaunching,
  relaunch: relaunchIsolated,
} = useIsolatedLaunch<true>("jsdos", romId, isRelaunchMarker);

// Only the top document can keep these keys from the browser, Escape included,
// while a game is in fullscreen.
interface KeyboardLock {
  lock?: (keys: string[]) => Promise<void>;
  unlock?: () => void;
}
const { keyboard } = navigator as { keyboard?: KeyboardLock };

async function onPlay() {
  const currentRom = rom.value;
  const userId = authStore.user?.id;
  if (!currentRom || userId == null) return;

  if (!hasSharedArrayBuffer()) {
    if (!relaunchIsolated(true)) snackbar.error(t("play.https-required"));
    return;
  }

  // Resolves at once when the mount-time load already landed.
  let runtime: JsDosRuntime;
  try {
    runtime = await loadJsDosRuntime();
  } catch {
    snackbar.error(t("play.stream-error-generic"));
    return;
  }

  const key = jsDosChangesKey(userId, currentRom.id);
  const fileName = `${currentRom.fs_name_no_ext}.changes`;
  preparing.value = true;
  try {
    const legacy = await readLegacyChanges(key, fileName);
    const saves = (await saveSync.prepare(currentRom, legacy)) ?? [];
    if (legacy.length) await forgetLegacyChanges(key);
    changes = saves.find((save) => save.slot === AUTOSAVE_SLOT)?.bytes ?? null;
  } catch (error) {
    console.error("[js-dos] Save storage failed", error);
    snackbar.error(t("play.stream-error-generic"));
    return;
  } finally {
    preparing.value = false;
  }
  if (!alive.value) return;

  saveSync.start();
  launch = {
    runtime,
    bundleUrl: getDownloadPath({
      rom: currentRom,
      fileIDs: jsDosBundleFileIds(currentRom),
      purpose: "play",
    }),
    changesKey: key,
    settings: readJsDosSettings(),
  };
  frameDocument.value = jsDosDocument();
  gameRunning.value = true;

  await nextTick();
  // Asked for here, while the click on Play still allows it.
  if (fullscreenOnPlay.value) void enterFullscreen();
  // Denied where another player holds it, or outside fullscreen support.
  void keyboard?.lock?.(["KeyW", "Escape"]).catch(() => undefined);
}

async function pushChanges(bytes: Uint8Array) {
  const target = rom.value;
  if (!target) return;
  changes = bytes;
  await saveSync.capture([
    {
      slot: AUTOSAVE_SLOT,
      fileName: `${target.fs_name_no_ext}.changes`,
      bytes,
      updatedAt: Date.now(),
    },
  ]);
  if (!(await saveSync.push())) throw new Error("Save upload failed");
}

async function setFullscreen(on: boolean): Promise<boolean> {
  await (on ? enterFullscreen() : exitFullscreen());
  return isFullscreen.value;
}

// Nothing is running, so give the launch view back for another try.
function abortPlay(reason: string) {
  console.error("[js-dos] Start failed", reason);
  snackbar.error(t("play.stream-error-generic"));
  stopDos();
  saveSync.stop();
  frameDocument.value = "";
  gameRunning.value = false;
}

function onFrameLoad() {
  const view = frame.value?.contentWindow;
  const target = rom.value;
  if (!view || !target) return;
  if (!launch) {
    // The page js-dos ran in is gone, and what it had not saved with it.
    dos?.close();
    return;
  }

  const { bundleUrl } = launch;
  dos = startJsDos(view, launch, {
    openBundle: () => openBundle(bundleUrl),
    pullChanges: () => changes,
    pushChanges,
    setFullscreen,
    writeSetting: writeJsDosSetting,
    started: () => playSession.start(target),
    failed: abortPlay,
  });
  launch = null;
  if (isFullscreen.value) dos.fullscreenChanged(true);
  // Browsers deliver keyboard input only to the focused frame.
  focusFromInput(frame.value);
}

watch(isFullscreen, (on) => dos?.fullscreenChanged(on));

function stopDos() {
  const handle = dos;
  dos = null;
  if (!handle) return;
  handle.stop();
  handle.close();
  keyboard?.unlock?.();
}

async function saveQuietly(handle: JsDosPlayer) {
  try {
    return await handle.save();
  } catch (error) {
    console.error("[js-dos] Final save failed", error);
    return false;
  }
}

function teardown() {
  playSession.flush();
  stopDos();
  saveSync.stop();
}

async function leavePlayer(destination: string) {
  if (quitting.value) return;
  quitting.value = true;

  const handle = dos;
  if (handle && !(await saveQuietly(handle))) {
    snackbar.error(t("play.stream-save-unconfirmed"));
    const discard = await confirm({
      title: t("play.jsdos-quit-without-saving"),
      confirmText: t("common.discard"),
      cancelText: t("common.cancel"),
      tone: "danger",
    });
    if (!discard) {
      quitting.value = false;
      focusFromInput(frame.value);
      return;
    }
  }

  teardown();
  exit.leave(destination);
}

function onlyQuit() {
  void leavePlayer(`/rom/${romId}`);
}

useUnloadGuard(() => !!dos && !quitting.value);

onMounted(async () => {
  // The runtime reads nothing from the ROM payload, so overlap the two loads.
  // Not on a leg about to relaunch, which would throw the bundle away.
  if (hasSharedArrayBuffer()) {
    void loadJsDosRuntime().catch((e: unknown) => console.error(e));
  }

  const romResponse = await romApi.getRom({ romId });
  rom.value = romResponse.data;

  if (relaunched) void onPlay();
});

onBeforeRouteLeave((to) => {
  // With nothing running there is nothing to save first.
  if (!dos) return exit.guard(to);
  void leavePlayer(to.fullPath);
  return false;
});

useEventListener(window, "pagehide", () => playSession.flush());

onBeforeUnmount(teardown);
</script>

<template>
  <PlayerShell
    :hero-rom="heroRom"
    :title="title"
    :platform-label="platformLabel"
    :rom-id="romId"
    :ready="!!rom && !relaunching && !preparing"
    :running="gameRunning"
    :quitting="quitting"
    @play="onPlay"
    @quit="onlyQuit"
  >
    <template #settings>
      <RSwitch v-model="fullscreenOnPlay" :label="t('play.full-screen')" />
    </template>

    <template #stage>
      <iframe
        v-if="frameDocument"
        ref="frame"
        class="r-jsdos__stage"
        :srcdoc="frameDocument"
        :sandbox="JSDOS_SANDBOX"
        :title="title"
        :allow="JSDOS_ALLOW"
        @load="onFrameLoad"
      />
    </template>
  </PlayerShell>
</template>

<style scoped>
.r-jsdos__stage {
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
}
</style>
