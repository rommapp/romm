<script setup lang="ts">
// Owns the app-wide `<audio>` and chiptune players, so playback survives route
// changes. Floats on desktop; on phones the top bar's NowPlayingPill opens it.
import { useEventListener, useTimeoutFn } from "@vueuse/core";
import { storeToRefs } from "pinia";
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { releaseMedia } from "@/app/game-media/releaseMedia";
import NowPlayingCard from "@/app/islands/music/components/NowPlayingCard.vue";
import { useMediaSession } from "@/app/islands/music/composables/useMediaSession";
import { useMiniPlayerVisible } from "@/app/islands/music/composables/useMiniPlayerVisible";
import { useSoundtrackResume } from "@/app/islands/music/composables/useSoundtrackResume";
import useSoundtrackPlayer, {
  type SoundtrackSink,
} from "@/app/islands/music/store";
import { ChiptunePlayer } from "@/app/islands/music/utils/chiptunePlayer";
import { isChiptuneFile } from "@/app/islands/music/utils/soundtrackTracks";
import storePlaying from "@/app/stores/playing";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const snackbar = useSnackbar();
const store = useSoundtrackPlayer();
const { track, hasNext } = storeToRefs(store);
const { smAndDown } = useBreakpoint();
const visible = useMiniPlayerVisible();
const playingStore = storePlaying();

const audioEl = ref<HTMLAudioElement | null>(null);
const chiptune = shallowRef<ChiptunePlayer | null>(null);
// Whichever of the two is playing the current track. Events from the other
// are dropped, since pausing one while the other starts fires out of order.
let active: HTMLAudioElement | ChiptunePlayer | null = null;
let cancelResume: AbortController | null = null;
let cancelFade: (() => void) | null = null;

// On phones the mini player lives in the top bar, which a running game hides,
// so the music pauses rather than play on with no controls.
const musicBlocked = computed(
  () => playingStore.stageActive && smAndDown.value,
);
watch(musicBlocked, (isBlocked) => {
  if (isBlocked) active?.pause();
});
useMediaSession(() => musicBlocked.value);

// Track loads, seeks and short stalls often resolve within a second; buffering
// is only reported once a wait outlasts that, so the covers don't flash.
const BUFFERING_DELAY_MS = 1000;
const { start: scheduleBuffering, stop: cancelBuffering } = useTimeoutFn(
  () => store.setBuffering(true),
  BUFFERING_DELAY_MS,
  { immediate: false },
);

function setBuffered() {
  cancelBuffering();
  store.setBuffering(false);
}

function getChiptune(): ChiptunePlayer {
  chiptune.value ??= new ChiptunePlayer();
  return chiptune.value;
}

function activate(sink: HTMLAudioElement | ChiptunePlayer) {
  active = sink;
  store.setAudioRef(sink);
}

onMounted(() => {
  if (audioEl.value) activate(audioEl.value);
});

function disarmResume() {
  cancelResume?.abort();
  cancelResume = null;
}

const RESUME_FADE_MS = 1000;
const FADE_STEP_MS = 50;

function stopFade() {
  cancelFade?.();
  cancelFade = null;
}

// Eased, since a linear ramp sounds like it jumps in. Reads the store's volume
// on each step, so moving the slider mid-fade sticks.
function fadeIn(sink: SoundtrackSink) {
  stopFade();
  const startedAt = Date.now();
  sink.volume = 0;
  const timer = setInterval(() => {
    const progress = Math.min(1, (Date.now() - startedAt) / RESUME_FADE_MS);
    sink.volume = store.volume * progress ** 2;
    if (progress === 1) stopFade();
  }, FADE_STEP_MS);
  cancelFade = () => {
    clearInterval(timer);
    sink.volume = store.volume;
  };
}

onBeforeUnmount(() => {
  disarmResume();
  stopFade();
  store.setAudioRef(null);
  chiptune.value?.close();
});

// Browsers refuse audio until the user interacts, so a session that was playing
// starts after a press is handled. Esc and gamepad presses don't count as one.
function resumeOnFirstInteraction(sink: SoundtrackSink) {
  const controller = new AbortController();
  cancelResume = controller;
  const start = () => {
    setTimeout(() => {
      if (controller.signal.aborted || !sink.paused || musicBlocked.value)
        return;
      fadeIn(sink);
      void sink.play().catch(stopFade);
    });
  };
  for (const name of ["click", "keyup"]) {
    window.addEventListener(name, start, {
      capture: true,
      signal: controller.signal,
    });
  }
}

watch(track, async (t) => {
  const el = audioEl.value;
  if (!el) return;
  disarmResume();
  stopFade();
  const resume = store.pendingResume;
  if (!t) {
    setBuffered();
    releaseMedia(el);
    chiptune.value?.unload();
    return;
  }

  // The store flags a new track as buffering; hold that back like any wait.
  store.setBuffering(false);
  // A paused `<audio>` with preload="metadata" never reaches "canplay".
  if (!resume) scheduleBuffering();
  const sink = isChiptuneFile(t.fileName) ? getChiptune() : el;
  activate(sink);
  if (sink instanceof ChiptunePlayer) {
    releaseMedia(el);
    void sink.load(t.url);
    // `load` resets the position before its first await; the player seeks
    // to this one once the file is in.
    if (resume) sink.currentTime = resume.position;
  } else {
    chiptune.value?.unload();
    el.src = t.url;
    try {
      el.load();
    } catch {
      // ignore
    }
    if (resume) {
      el.addEventListener(
        "loadedmetadata",
        () => {
          if (track.value === t) el.currentTime = resume.position;
        },
        { once: true },
      );
    }
  }
  if (resume) {
    if (resume.autoplay) resumeOnFirstInteraction(sink);
    return;
  }
  try {
    await sink.play();
  } catch {
    // Autoplay may be blocked; the user can hit play in the UI. A refused
    // `<audio>` start fires no pause event, and the last sink's is dropped.
    if (track.value === t && sink.paused) store.setPlaying(false);
  }
});

const sinkHandlers: Record<string, () => void> = {
  play() {
    // Started some other way (a media key), so a later press mustn't restart it.
    disarmResume();
    store.setPlaying(true);
    setBuffered();
  },
  pause() {
    stopFade();
    store.setPlaying(false);
  },
  ended() {
    store.setPlaying(false);
    if (hasNext.value) store.next();
  },
  timeupdate() {
    store.reportCurrentTime(active?.currentTime || 0);
  },
  loadedmetadata() {
    store.setDuration(active?.duration || 0);
  },
  waiting() {
    scheduleBuffering();
  },
  canplay() {
    setBuffered();
  },
  error() {
    cancelBuffering();
    // A restored track that no longer loads (deleted, or no longer visible)
    // is dropped quietly, so it doesn't toast on every page load.
    if (store.pendingResume) {
      store.stop();
      return;
    }
    store.setError();
    snackbar.error(t("rom.cant-play-track"), { timeout: 3000 });
  },
};

const sinks = computed(() =>
  [audioEl.value, chiptune.value].filter((sink) => sink !== null),
);
for (const [name, handler] of Object.entries(sinkHandlers)) {
  useEventListener(sinks, name, (event: Event) => {
    if (event.target === active) handler();
  });
}

useSoundtrackResume();
</script>

<template>
  <!-- Persistent audio element: hidden, always mounted. -->
  <!-- eslint-disable-next-line vuejs-accessibility/media-has-caption -->
  <audio
    ref="audioEl"
    class="r-mp__audio"
    preload="metadata"
    aria-hidden="true"
  />

  <Transition name="r-mp-slide">
    <div v-if="visible && !smAndDown" class="r-mp">
      <NowPlayingCard />
    </div>
  </Transition>
</template>

<style scoped>
.r-mp__audio {
  display: none;
}

.r-mp {
  position: fixed;
  right: calc(16px + var(--r-safe-r));
  bottom: calc(16px + var(--r-safe-b));
  z-index: var(--r-z-toast, 2200);
  width: 380px;
  max-width: calc(100vw - 32px);
  background: var(--r-color-panel);
  border: 1px solid var(--r-color-panel-border);
  border-radius: var(--r-radius-lg);
  box-shadow:
    0 20px 60px color-mix(in srgb, black 70%, transparent),
    0 4px 20px color-mix(in srgb, black 40%, transparent);
  backdrop-filter: blur(28px);
  overflow: hidden;
}

/* ── Enter / leave motion ───────────────────────────────────── */
.r-mp-slide-enter-from,
.r-mp-slide-leave-to {
  transform: translate(20%, 120%);
  opacity: 0;
}
.r-mp-slide-enter-active,
.r-mp-slide-leave-active {
  transition:
    transform 0.32s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.25s ease;
}
@media (prefers-reduced-motion: reduce) {
  .r-mp-slide-enter-active,
  .r-mp-slide-leave-active {
    transition: opacity 0.2s ease;
  }
  .r-mp-slide-enter-from,
  .r-mp-slide-leave-to {
    transform: none;
  }
}
</style>
