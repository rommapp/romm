<script setup lang="ts">
// A YouTube player driven over the embed's postMessage API, so it joins the
// one-clip-at-a-time rule and gets a play/pause control pads can reach.
import { useEventListener } from "@vueuse/core";
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { RButton } from "@/lib";
import storeHeartbeat from "@/stores/heartbeat";
import { claimPlayer, releasePlayer } from "@/utils/releaseMedia";

const props = defineProps<{
  videoId: string;
  title: string;
  suspended?: boolean;
}>();

// YT.PlayerState.PLAYING
const PLAYING = 1;

const { t } = useI18n();
const heartbeat = storeHeartbeat();
const frame = ref<HTMLIFrameElement | null>(null);
const playing = ref(false);
const owner = {};

const baseUrl = computed(() => heartbeat.value.FRONTEND.YOUTUBE_BASE_URL);
const playerOrigin = computed(() => new URL(baseUrl.value).origin);
const src = computed(() => {
  const url = new URL(
    `${baseUrl.value}/embed/${encodeURIComponent(props.videoId)}`,
  );
  url.searchParams.set("enablejsapi", "1");
  url.searchParams.set("origin", window.location.origin);
  return url.toString();
});

// Not in Vue's IframeHTMLAttributes typings yet.
const embedAttrs = { credentialless: "" } as Record<string, string>;

function post(message: Record<string, unknown>) {
  frame.value?.contentWindow?.postMessage(
    JSON.stringify(message),
    playerOrigin.value,
  );
}

function command(func: "playVideo" | "pauseVideo") {
  post({ event: "command", func, args: [] });
}

function pause() {
  command("pauseVideo");
}

// The player only reports its state after the page says it is listening.
function onLoad() {
  playing.value = false;
  post({ event: "listening", id: props.videoId, channel: "widget" });
}

function playerState(data: unknown): number | undefined {
  if (typeof data !== "string") return undefined;
  try {
    const msg = JSON.parse(data);
    if (msg.event === "onStateChange" && typeof msg.info === "number") {
      return msg.info;
    }
    if (
      msg.event === "infoDelivery" &&
      typeof msg.info?.playerState === "number"
    ) {
      return msg.info.playerState;
    }
  } catch {
    // Other widgets on the page post non-JSON messages.
  }
  return undefined;
}

useEventListener(window, "message", (event: MessageEvent) => {
  if (!frame.value || event.source !== frame.value.contentWindow) return;
  if (event.origin !== playerOrigin.value) return;
  const state = playerState(event.data);
  if (state === undefined) return;
  playing.value = state === PLAYING;
  if (playing.value) claimPlayer(owner, pause);
});

function toggle() {
  command(playing.value ? "pauseVideo" : "playVideo");
}

watch(
  () => props.suspended,
  (suspended) => {
    if (suspended) pause();
  },
);

onBeforeUnmount(() => releasePlayer(owner));
</script>

<template>
  <div class="r-youtube-embed">
    <iframe
      ref="frame"
      class="r-youtube-embed__frame"
      :src="src"
      :title="title"
      v-bind="embedAttrs"
      loading="lazy"
      allow="
        accelerometer;
        autoplay;
        clipboard-write;
        encrypted-media;
        gyroscope;
        picture-in-picture;
        web-share;
      "
      referrerpolicy="strict-origin-when-cross-origin"
      allowfullscreen
      @load="onLoad"
    />
    <RButton
      class="r-youtube-embed__toggle"
      :icon="playing ? 'mdi-pause' : 'mdi-play'"
      size="small"
      variant="flat"
      :aria-label="playing ? t('rom.media-pause') : t('rom.media-play')"
      :tooltip="playing ? t('rom.media-pause') : t('rom.media-play')"
      @click="toggle"
    />
  </div>
</template>

<style scoped>
.r-youtube-embed {
  position: relative;
}

.r-youtube-embed__frame {
  display: block;
  height: var(--art-h);
  max-width: var(--art-w);
  aspect-ratio: 16 / 9;
  border: 0;
  border-radius: var(--r-radius-art);
  background: var(--r-color-cover-placeholder);
}

/* Sits on the video, so it needs the fixed overlay scrim to stay legible.
   Hidden until hover or focus so it doesn't cover the player's own title. */
.r-button.r-youtube-embed__toggle {
  position: absolute;
  top: 6px;
  inset-inline-start: 6px;
  background: var(--r-color-overlay-scrim-strong);
  color: var(--r-color-overlay-fg);
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-youtube-embed:hover .r-youtube-embed__toggle,
.r-youtube-embed__toggle:focus-visible,
html[data-input="pad"] .r-youtube-embed__toggle,
html[data-input="key"] .r-youtube-embed__toggle,
html[data-bp~="sm-and-down"] .r-youtube-embed__toggle {
  opacity: 1;
}
</style>
