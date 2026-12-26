<script setup lang="ts">
// Plays interactive fiction (Z-machine, Glulx, Hugo, TADS) through Parchment.
import { useEventListener } from "@vueuse/core";
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave } from "vue-router";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { usePlayingWhile } from "@/app/composables/useStageActive";
import { useThemeMode } from "@/app/composables/useThemeMode";
import {
  openParchment,
  parchmentDocument,
  parchmentStorageId,
  type ParchmentPlayer,
  type ParchmentWindow,
} from "@/app/games/_rom/players/_parchment/parchmentPlayer";
import {
  findStoryFile,
  readStory,
  type ParchmentStory,
} from "@/app/games/_rom/players/_parchment/parchmentStory";
import PlayerShell from "@/app/games/_rom/players/shared/PlayerShell.vue";
import { useDeviceSaveSync } from "@/app/games/_rom/players/shared/useDeviceSaveSync";
import { usePlayerExit } from "@/app/games/_rom/players/shared/usePlayerExit";
import { usePlayerHero } from "@/app/games/_rom/players/shared/usePlayerHero";
import { useFullscreenPref } from "@/app/play/useFullscreenPref";
import { usePlaySession } from "@/app/play/usePlaySession";
import { usePlayerFullscreen } from "@/app/play/usePlayerFullscreen";
import romApi from "@/app/services/api/rom";
import DocsLink from "@/app/shared/DocsLink.vue";
import storeAuth from "@/app/stores/auth";
import type { DetailedRom } from "@/app/stores/roms";
import { getDownloadPath } from "@/app/utils";
import { RSpinner, RSwitch } from "@/lib";
import { useIsAlive } from "@/lib/composables/useIsAlive";
import { useUnloadGuard } from "@/lib/composables/useUnloadGuard";
import { focusFromInput } from "@/lib/utils/autofocus";

const { t } = useI18n();
const exit = usePlayerExit();
const alive = useIsAlive();
const authStore = storeAuth();
const { fullscreenOnPlay } = useFullscreenPref();
const { isDark } = useThemeMode();
const playSession = usePlaySession();
const snackbar = useSnackbar();

const rom = shallowRef<DetailedRom | null>(null);
// The seeded rom is only a placeholder; the launch waits for the fetched one.
const romFetched = ref(false);
const gameRunning = ref(false);
// The game takes the keyboard inside its frame, so app hotkeys stand down.
usePlayingWhile(gameRunning);
const preparing = ref(false);
const quitting = ref(false);
const frame = ref<HTMLIFrameElement | null>(null);
const { enter: enterFullscreen } = usePlayerFullscreen(frame);
// Set once at launch: a new value would reload the frame and lose the game.
const frameDocument = ref("");
let story: ParchmentStory | null = null;
let player: ParchmentPlayer | null = null;

const { romId, heroRom, title, platformLabel } = usePlayerHero(rom);

function storageId(): string {
  return parchmentStorageId(romId, authStore.user?.id ?? 0);
}

const saveSync = useDeviceSaveSync({
  emulator: "parchment",
  read: () => player?.readSaves() ?? Promise.resolve([]),
});

async function fetchStory(target: DetailedRom): Promise<ParchmentStory | null> {
  const file = findStoryFile(target);
  const response = await fetch(
    getDownloadPath({
      rom: target,
      fileIDs: file ? [file.id] : [],
      purpose: "play",
    }),
  );
  if (!response.ok) throw new Error(`ROM request failed: ${response.status}`);
  return readStory(
    file?.file_name ?? target.fs_name,
    new Uint8Array(await response.arrayBuffer()),
  );
}

function failLaunch(error: unknown) {
  console.error("[Parchment] Launch failed", error);
  snackbar.error(t("play.parchment-load-failed"));
  teardown();
  preparing.value = false;
  gameRunning.value = false;
}

async function onPlay() {
  const currentRom = rom.value;
  if (!currentRom || preparing.value) return;

  preparing.value = true;
  try {
    story = await fetchStory(currentRom);
  } catch (error) {
    if (alive.value) failLaunch(error);
    return;
  }
  if (!alive.value) return;
  if (!story) {
    preparing.value = false;
    snackbar.error(t("play.parchment-no-story"));
    return;
  }

  frameDocument.value = parchmentDocument(storageId(), isDark.value);
  gameRunning.value = true;
  await nextTick();
  if (fullscreenOnPlay.value) {
    void enterFullscreen();
  }
}

async function onFrameLoad() {
  const view = frame.value?.contentWindow as ParchmentWindow | null | undefined;
  const currentRom = rom.value;
  const launching = story;
  if (!view || !currentRom || !launching || player) return;
  const abandoned = () => !alive.value || quitting.value;

  try {
    const opened = await openParchment(view, storageId());
    const saves = await saveSync.prepare(currentRom, await opened.readSaves());
    if (abandoned()) return;
    if (saves) await opened.restoreSaves(saves);
    await opened.play(launching);
    if (abandoned()) return;
    player = opened;
  } catch (error) {
    if (!abandoned()) failLaunch(error);
    return;
  }

  preparing.value = false;
  saveSync.start();
  playSession.start(currentRom);
  // Browsers deliver keyboard input only to the focused frame.
  focusFromInput(frame.value);
}

function teardown() {
  saveSync.stop();
  playSession.flush();
  player = null;
  story = null;
}

async function leavePlayer(destination: string) {
  if (quitting.value) return;
  quitting.value = true;

  if (!(await saveSync.flush())) {
    if (!(await saveSync.confirmDiscard())) {
      quitting.value = false;
      return;
    }
  }

  teardown();
  exit.leave(destination);
}

function onlyQuit() {
  void leavePlayer(`/rom/${romId}`);
}

useUnloadGuard(() => gameRunning.value && !quitting.value);

onMounted(async () => {
  const romResponse = await romApi.getRom({ romId });
  if (!alive.value) return;
  rom.value = romResponse.data;
  romFetched.value = true;
});

onBeforeRouteLeave((to) => {
  if (!saveSync.isActive()) return exit.guard(to);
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
    :ready="romFetched && !preparing"
    :running="gameRunning"
    :quitting="quitting"
    @play="onPlay"
    @quit="onlyQuit"
  >
    <template #settings>
      <RSwitch v-model="fullscreenOnPlay" :label="t('play.full-screen')" />
    </template>

    <template #brand>
      <div class="r-parchment__brand">
        <span>{{ t("play.powered-by") }}</span>
        <span class="r-parchment__brand-name">Parchment</span>
        <DocsLink docs="parchment" topic="Parchment" />
      </div>
    </template>

    <template #stage>
      <div class="r-parchment__stage">
        <iframe
          v-if="gameRunning"
          ref="frame"
          class="r-parchment__frame"
          :srcdoc="frameDocument"
          :title="t('play.parchment-screen')"
          allow="autoplay; fullscreen"
          @load="onFrameLoad"
        />
      </div>
      <div v-if="preparing" class="r-parchment__loading">
        <RSpinner />
      </div>
    </template>
  </PlayerShell>
</template>

<style scoped>
.r-parchment__brand {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-faint);
  font-style: italic;
}
.r-parchment__brand-name {
  font-style: normal;
  font-weight: 600;
  color: var(--r-color-fg-secondary);
}

.r-parchment__stage {
  box-sizing: border-box;
  height: 100%;
  background: var(--r-color-bg);
}
/* At this width the text would reach the Quit button, so the game starts below it. */
html[data-bp~="md-and-down"] .r-parchment__stage {
  padding-top: 72px;
}
.r-parchment__frame {
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
}
.r-parchment__loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
}
</style>
