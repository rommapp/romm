<script setup lang="ts">
// Plays HTML5 games in a sandboxed frame that can't act as the signed-in user.
import { useEventListener } from "@vueuse/core";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
} from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave } from "vue-router";
import PlayerShell from "@/components/Player/PlayerShell.vue";
import DocsLink from "@/components/shared/DocsLink.vue";
import { useDeviceSaveSync } from "@/composables/useDeviceSaveSync";
import { useFullscreenPref } from "@/composables/useFullscreenPref";
import { useIsAlive } from "@/composables/useIsAlive";
import { usePlaySession } from "@/composables/usePlaySession";
import { usePlayerExit } from "@/composables/usePlayerExit";
import { usePlayerFullscreen } from "@/composables/usePlayerFullscreen";
import { usePlayerHero } from "@/composables/usePlayerHero";
import { useSnackbar } from "@/composables/useSnackbar";
import { usePlayingWhile } from "@/composables/useStageActive";
import { useUnloadGuard } from "@/composables/useUnloadGuard";
import { RSpinner, RSwitch } from "@/lib";
import romApi from "@/services/api/rom";
import { AUTOSAVE_SLOT } from "@/services/api/save";
import type { DetailedRom } from "@/stores/roms";
import { focusFromInput } from "@/utils/autofocus";
import {
  applyHtml5Message,
  decodeHtml5Storage,
  encodeHtml5Storage,
  html5FrameName,
  type Html5Storage,
} from "@/utils/html5Storage";
import type { PlayerSaveFile } from "@/utils/saveSync";

const { t } = useI18n();
const exit = usePlayerExit();
const alive = useIsAlive();
const { fullscreenOnPlay } = useFullscreenPref();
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
// The sandboxed frame the game runs in, inside the page that `frame` holds.
const gameFrame = shallowRef<HTMLIFrameElement | null>(null);
// The stage and not the frame, so Quit stays in reach: a phone has no Escape key.
const stage = computed(() => frame.value?.parentElement);
const { enter: enterFullscreen, exit: exitFullscreen } =
  usePlayerFullscreen(stage);

// A sandbox lets a game send its own frame to another site, with its saves. Only
// the policy of the page holding it can stop that, and RomM's own page also embeds
// trailers and streams, so the game gets a page to itself.
const HOLDER_PAGE = `<!doctype html>
<meta http-equiv="Content-Security-Policy" content="frame-src 'self'">
<style>
  html, body { height: 100%; margin: 0; }
  iframe { display: block; width: 100%; height: 100%; border: 0; background: Canvas; }
</style>`;
const FRAME_PERMISSIONS = "autoplay; fullscreen; gamepad";

let gameUrl = "";
let storage: Html5Storage = {};
let unsaved = false;

const { romId, heroRom, title, platformLabel } = usePlayerHero(rom);

// Everything a game stores travels as one file in the autosave slot.
function changedSaveFiles(): PlayerSaveFile[] {
  const target = rom.value;
  if (!target || !unsaved) return [];
  unsaved = false;
  return [
    {
      slot: AUTOSAVE_SLOT,
      fileName: `${target.fs_name_no_ext}.storage.json`,
      bytes: encodeHtml5Storage(storage),
      updatedAt: Date.now(),
    },
  ];
}

const saveSync = useDeviceSaveSync({
  emulator: "html5",
  read: () => Promise.resolve(changedSaveFiles()),
  readOnUnload: changedSaveFiles,
});

function onMessage(event: MessageEvent<unknown>) {
  // The frame's origin is opaque, so its window is what identifies it.
  if (!gameFrame.value || event.source !== gameFrame.value.contentWindow)
    return;
  const next = applyHtml5Message(storage, event.data);
  if (!next) return;
  storage = next;
  unsaved = true;
}

function onHolderLoad() {
  const holder = frame.value?.contentDocument;
  if (!holder) return;
  holder.defaultView?.addEventListener("message", onMessage);

  const game = holder.createElement("iframe");
  // The browser reads the name only as it creates the frame.
  game.name = html5FrameName(storage);
  game.title = t("play.html5-screen");
  game.setAttribute(
    "sandbox",
    "allow-scripts allow-forms allow-modals allow-pointer-lock",
  );
  game.allow = FRAME_PERMISSIONS;
  game.addEventListener("load", onGameLoad);
  game.src = gameUrl;
  gameFrame.value = game;
  holder.body.append(game);
}

async function onPlay() {
  const currentRom = rom.value;
  if (!currentRom || preparing.value) return;

  preparing.value = true;
  try {
    const { data } = await romApi.launchHtml5Game({ romId: currentRom.id });
    const saves = await saveSync.prepare(currentRom);
    const held = saves?.find((save) => save.slot === AUTOSAVE_SLOT);
    if (!alive.value) return;
    storage = held ? decodeHtml5Storage(held.bytes) : {};
    unsaved = false;
    gameUrl = data.url;
  } catch (error) {
    if (!alive.value) return;
    console.error("[HTML5] Launch failed", error);
    snackbar.error(t("play.html5-load-failed"));
    preparing.value = false;
    return;
  }

  saveSync.start();
  gameRunning.value = true;
  await nextTick();
  if (fullscreenOnPlay.value) {
    void enterFullscreen();
  }
}

// Also fires for each page a game moves on to within its frame.
function onGameLoad() {
  if (preparing.value && rom.value) {
    preparing.value = false;
    playSession.start(rom.value);
  }
  // Browsers deliver keyboard input only to the focused frame.
  focusFromInput(gameFrame.value);
}

function teardown() {
  saveSync.stop();
  playSession.flush();
}

async function leavePlayer(destination: string) {
  if (quitting.value) return;
  quitting.value = true;

  // Or the fullscreen stage would cover the dialog below.
  await exitFullscreen();

  // The game runs on during the upload, so what it stored meanwhile goes too.
  const synced =
    (await saveSync.flush()) && (!unsaved || (await saveSync.flush()));
  if (!synced) {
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
      <div class="r-html5__brand">
        <span>HTML5</span>
        <DocsLink docs="html5" topic="HTML5" />
      </div>
    </template>

    <template #stage>
      <iframe
        v-if="gameRunning"
        ref="frame"
        class="r-html5__frame"
        :srcdoc="HOLDER_PAGE"
        :title="t('play.html5-screen')"
        :allow="FRAME_PERMISSIONS"
        @load="onHolderLoad"
      />
      <div v-if="preparing" class="r-html5__loading">
        <RSpinner />
      </div>
    </template>
  </PlayerShell>
</template>

<style scoped>
.r-html5__brand {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  font-size: var(--r-font-size-xs);
  font-weight: 600;
  color: var(--r-color-fg-secondary);
}
.r-html5__frame {
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
}
/* A game can be any colour behind Quit, so the button brings its own contrast. */
:deep(.r-player__quit.r-button.r-button--translucent) {
  background: var(--r-color-overlay-scrim-strong);
  color: var(--r-color-overlay-fg);
}
.r-html5__loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
}
</style>
