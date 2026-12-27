<script setup lang="ts">
// OnlineStage: the running game, its on-screen controls, what the room is
// waiting for, and the menu that Escape, a held Select+Start or a button opens.
import { useEventListener } from "@vueuse/core";
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  useTemplateRef,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import { useFullscreenPref } from "@/composables/useFullscreenPref";
import { useInputModality } from "@/composables/useInputModality";
import { usePlayerFullscreen } from "@/composables/usePlayerFullscreen";
import { usePlayingWhile } from "@/composables/useStageActive";
import type { OnlinePlay } from "@/islands/netplay/composables/useOnlinePlay";
import type { EndReason } from "@/islands/netplay/match";
import { RButton, RDialog, RSlider } from "@/lib";
import StageNotice from "./StageNotice.vue";
import TouchPad from "./TouchPad.vue";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ play: OnlinePlay; bezelUrl: string | null }>();

const { t } = useI18n();
const { modality } = useInputModality();
const { fullscreenOnPlay } = useFullscreenPref();
// The menu is teleported to the body, so the whole document has to go fullscreen.
const {
  isFullscreen,
  enter: enterFullscreen,
  exit: exitFullscreen,
  toggle: toggleFullscreen,
} = usePlayerFullscreen(document.documentElement);

const canvas = useTemplateRef<HTMLCanvasElement>("canvas");
const menuOpen = ref(false);
const volume = ref(100);
const muted = ref(false);

const { game, leaving } = props.play;
usePlayingWhile(() => !menuOpen.value);

const ENDINGS: Record<EndReason, string> = {
  refused: "netplay.ended-refused",
  unlike: "netplay.ended-unlike",
  unstable: "netplay.ended-unstable",
};

const gone = computed(() => game.missing.find(({ left }) => left));

const notice = computed(() => {
  if (leaving.value) {
    return { title: t("netplay.storing-save"), busy: true };
  }
  if (game.phase === "ended") {
    return {
      title: t(game.ended ? ENDINGS[game.ended] : "netplay.ended-seat"),
    };
  }
  if (gone.value) {
    return {
      title: t("netplay.player-left", { name: gone.value.name }),
      hint: props.play.lobby.link ? undefined : t("netplay.player-left-hint"),
    };
  }
  if (game.missing.length) {
    return {
      title: t("netplay.waiting-for", { name: game.missing[0]!.name }),
      hint: t("netplay.waiting-for-hint"),
      busy: true,
    };
  }
  if (game.phase === "loading") {
    return { title: t("netplay.starting"), busy: true };
  }
  if (game.phase === "syncing") {
    return { title: t("netplay.syncing"), busy: true };
  }
  if (game.pausedBy !== null) {
    return { title: t("netplay.paused-by", { name: game.pausedBy }) };
  }
  return null;
});
const canPlayOn = computed(
  () => game.missing.length > 0 && !props.play.lobby.link,
);

watch(menuOpen, (open) => props.play.setHandsOff(open));
watch([volume, muted], () =>
  props.play.setVolume(muted.value ? 0 : volume.value / 100),
);
// A gamepad can reach the choices only through the menu.
watch(
  () => game.phase === "ended" || !!gone.value,
  (stuck) => {
    if (stuck && modality.value === "pad") menuOpen.value = true;
  },
);

const CTRL = 17;
const ALT = 18;

/** Whether a key is the menu's or a shortcut's; a mapped modifier makes no shortcut. */
function isTyping(event: KeyboardEvent) {
  return (
    menuOpen.value ||
    event.metaKey ||
    (event.ctrlKey && !props.play.usesKey(CTRL)) ||
    (event.altKey && !props.play.usesKey(ALT))
  );
}

useEventListener(window, "keydown", (event: KeyboardEvent) => {
  if (isTyping(event)) return;
  // The stored mappings name keys by this code, as EmulatorJS does.
  if (props.play.pressKey(event.keyCode)) event.preventDefault();
  else if (event.key === "Escape" && !event.repeat) {
    event.preventDefault();
    menuOpen.value = true;
  }
});
useEventListener(window, "keyup", (event: KeyboardEvent) => {
  props.play.releaseKey(event.keyCode);
});
useEventListener(window, "blur", () => props.play.releaseAll());
useEventListener(window, "gamepad:exitchord", () => (menuOpen.value = true));

onMounted(() => {
  props.play.attach(canvas.value);
  if (fullscreenOnPlay.value) void enterFullscreen();
});
onBeforeUnmount(() => {
  props.play.attach(null);
  if (isFullscreen.value) void exitFullscreen();
});

function togglePause() {
  props.play.pause(game.pausedBy === null);
  menuOpen.value = false;
}

function playOn() {
  props.play.playWithoutMissing();
  menuOpen.value = false;
}

function leave() {
  menuOpen.value = false;
  void props.play.leave();
}
</script>

<template>
  <div class="online-stage" v-bind="$attrs">
    <div class="online-stage__viewport">
      <canvas
        ref="canvas"
        class="online-stage__screen"
        :style="{ '--online-stage-aspect': game.aspect }"
        role="img"
        :aria-label="t('netplay.screen')"
      />
      <img
        v-if="bezelUrl"
        :src="bezelUrl"
        class="online-stage__bezel"
        alt=""
        aria-hidden="true"
        draggable="false"
      />
      <StageNotice
        v-if="notice"
        :title="notice.title"
        :hint="notice.hint"
        :busy="notice.busy"
      >
        <template v-if="!leaving" #actions>
          <RButton
            v-if="canPlayOn"
            variant="flat"
            color="primary"
            @click="playOn"
          >
            {{ t("netplay.play-without") }}
          </RButton>
          <RButton
            v-if="game.pausedBy !== null"
            variant="flat"
            color="primary"
            prepend-icon="mdi-play"
            @click="togglePause"
          >
            {{ t("play.resume") }}
          </RButton>
          <RButton
            v-if="game.phase === 'ended' || game.missing.length"
            variant="outlined"
            @click="leave"
          >
            {{ t("netplay.leave-game") }}
          </RButton>
        </template>
      </StageNotice>
    </div>

    <TouchPad
      v-if="modality === 'touch' && play.layout.value"
      class="online-stage__pad"
      :layout="play.layout.value"
      @change="play.touch"
    />

    <RButton
      class="online-stage__menu"
      variant="translucent"
      icon="mdi-menu"
      :aria-label="t('netplay.menu')"
      :title="t('netplay.menu')"
      @click="menuOpen = true"
    />

    <RDialog v-model="menuOpen" icon="mdi-controller" :width="380">
      <template #header>{{ t("netplay.game-menu") }}</template>
      <template #content>
        <div class="online-stage__options">
          <RButton
            block
            variant="flat"
            color="primary"
            prepend-icon="mdi-play"
            @click="menuOpen = false"
          >
            {{ t("play.resume") }}
          </RButton>
          <RButton
            v-if="canPlayOn"
            block
            variant="outlined"
            prepend-icon="mdi-account-off-outline"
            @click="playOn"
          >
            {{ t("netplay.play-without") }}
          </RButton>
          <RButton
            v-if="game.phase === 'playing' && game.pausedBy === null"
            block
            variant="outlined"
            prepend-icon="mdi-pause"
            @click="togglePause"
          >
            {{ t("play.pause") }}
          </RButton>
          <RButton
            block
            variant="outlined"
            :prepend-icon="
              isFullscreen ? 'mdi-fullscreen-exit' : 'mdi-fullscreen'
            "
            @click="toggleFullscreen"
          >
            {{ t(isFullscreen ? "play.exit-full-screen" : "play.full-screen") }}
          </RButton>
          <div class="online-stage__volume">
            <RButton
              variant="text"
              :icon="muted ? 'mdi-volume-off' : 'mdi-volume-high'"
              :aria-label="t(muted ? 'play.unmute' : 'play.mute')"
              :title="t(muted ? 'play.unmute' : 'play.mute')"
              @click="muted = !muted"
            />
            <RSlider
              v-model="volume"
              :disabled="muted"
              :aria-label="t('netplay.volume')"
            />
          </div>
          <RButton
            block
            variant="outlined"
            color="error"
            prepend-icon="mdi-exit-to-app"
            @click="leave"
          >
            {{ t("netplay.leave-game") }}
          </RButton>
        </div>
      </template>
    </RDialog>
  </div>
</template>

<style scoped>
.online-stage {
  position: fixed;
  inset: var(--r-stage-inset);
  z-index: 1;
  display: flex;
  flex-direction: column;
  background: var(--r-color-canvas-bg);
}
.online-stage__viewport {
  position: relative;
  display: grid;
  flex: 1 1 0;
  min-height: 0;
  place-items: center;
  container-type: size;
}
/* The largest box of the console's shape that fits both ways. */
.online-stage__screen {
  display: block;
  width: min(100cqw, 100cqh * var(--online-stage-aspect));
  aspect-ratio: var(--online-stage-aspect);
  image-rendering: pixelated;
}
.online-stage__bezel {
  position: absolute;
  inset: 0;
  width: auto;
  max-width: 100%;
  height: 100%;
  margin: auto;
  pointer-events: none;
  user-select: none;
}
.online-stage__pad {
  flex: 0 0 auto;
  box-sizing: border-box;
  padding: 12px max(16px, var(--r-safe-r)) max(16px, var(--r-safe-b))
    max(16px, var(--r-safe-l));
}
.online-stage .online-stage__menu {
  background-color: var(--r-color-overlay-border);
  color: var(--r-color-overlay-fg);
  position: absolute;
  top: max(12px, var(--r-safe-t));
  right: max(12px, var(--r-safe-r));
  z-index: 2;
}
.online-stage__options {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.online-stage__volume {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
