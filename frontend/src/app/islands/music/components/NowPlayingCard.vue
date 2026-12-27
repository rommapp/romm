<script setup lang="ts">
// The mini player's body in the soundtrack header's look. Floats in a corner on
// desktop and opens as a sheet from the top bar on phones.
import { storeToRefs } from "pinia";
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import AmbientArt from "@/app/islands/music/components/AmbientArt.vue";
import NowPlayingChips from "@/app/islands/music/components/NowPlayingChips.vue";
import SeekBar from "@/app/islands/music/components/SeekBar.vue";
import VolumeControl from "@/app/islands/music/components/VolumeControl.vue";
import useSoundtrackPlayer from "@/app/islands/music/store";
import {
  nowPlayingCaption,
  playerCoverUrl,
} from "@/app/islands/music/utils/soundtrackTracks";
import { ROUTES } from "@/app/plugins/router";
import { RButton, RSpinner } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const router = useRouter();
const store = useSoundtrackPlayer();
const {
  track,
  meta,
  playlist,
  currentIndex,
  isPlaying,
  isBuffering,
  hasPrevious,
  hasNext,
  isShuffled,
} = storeToRefs(store);

const coverUrl = computed(() => playerCoverUrl(meta.value));
const title = computed(() => meta.value.title || track.value?.fileName || "");
const caption = computed(() => nowPlayingCaption(meta.value));
const position = computed(() => currentIndex.value + 1);

function openRom() {
  if (!track.value) return;
  // Straight to the Soundtrack subtab, where the full player takes over.
  void router.push({
    name: ROUTES.ROM,
    params: { rom: track.value.romId },
    query: { tab: "media", subtab: "soundtrack" },
  });
}
</script>

<template>
  <div
    class="r-np-card"
    role="region"
    :aria-label="t('rom.soundtrack-player')"
    v-bind="$attrs"
  >
    <AmbientArt :url="coverUrl" />

    <div class="r-np-card__head">
      <div class="r-np-card__cover">
        <img :src="coverUrl" class="r-np-card__cover-img" alt="" />
        <div v-if="isBuffering" class="r-np-card__buffering" aria-hidden="true">
          <RSpinner :size="24" :width="2" color="white" />
        </div>
      </div>

      <div class="r-np-card__text">
        <p class="r-np-card__title" :title="title">{{ title }}</p>
        <p class="r-np-card__caption" :title="caption">{{ caption }}</p>
        <NowPlayingChips
          :key="track?.fileId ?? ''"
          :tags="meta"
          :position="position"
          :total="playlist.length"
        />
      </div>

      <div class="r-np-card__actions">
        <RButton
          icon="mdi-open-in-new"
          variant="text"
          size="small"
          :tooltip="t('rom.soundtrack-open-rom-tooltip')"
          :aria-label="t('rom.soundtrack-open-rom-tooltip')"
          @click="openRom"
        />
        <RButton
          icon="mdi-close"
          variant="text"
          size="small"
          :tooltip="t('rom.soundtrack-close-player')"
          :aria-label="t('rom.soundtrack-close-player')"
          @click="store.stop()"
        />
      </div>
    </div>

    <div class="r-np-card__transport">
      <RButton
        icon="mdi-shuffle"
        variant="text"
        size="small"
        :active="isShuffled"
        :tooltip="t('common.shuffle')"
        :aria-label="t('common.shuffle')"
        @click="store.toggleShuffle()"
      />
      <RButton
        icon="mdi-skip-previous"
        variant="text"
        size="small"
        :disabled="!hasPrevious"
        :tooltip="t('rom.soundtrack-previous')"
        :aria-label="t('rom.soundtrack-previous')"
        @click="store.previous()"
      />
      <RButton
        :icon="isPlaying ? 'mdi-pause' : 'mdi-play'"
        variant="flat"
        color="primary"
        :tooltip="
          isPlaying ? t('rom.soundtrack-pause') : t('rom.soundtrack-play')
        "
        :aria-label="
          isPlaying ? t('rom.soundtrack-pause') : t('rom.soundtrack-play')
        "
        @click="store.togglePlayPause()"
      />
      <RButton
        icon="mdi-skip-next"
        variant="text"
        size="small"
        :disabled="!hasNext"
        :tooltip="t('rom.soundtrack-next')"
        :aria-label="t('rom.soundtrack-next')"
        @click="store.next()"
      />
      <VolumeControl size="small" />
    </div>

    <SeekBar />
  </div>
</template>

<style scoped>
.r-np-card {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  padding: var(--r-space-4);
  color: var(--r-color-fg);
}

.r-np-card__head {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: var(--r-space-3);
  align-items: start;
}

.r-np-card__cover {
  position: relative;
  width: 72px;
  height: 72px;
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-cover-placeholder);
  border: 1px solid var(--r-color-border);
}

.r-np-card__cover-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.r-np-card__buffering {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, black 45%, transparent);
}

.r-np-card__text {
  align-self: center;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
}

/* One line each, reserved even when empty, so the card never resizes. */
.r-np-card__title,
.r-np-card__caption {
  margin: 0;
  min-height: 1lh;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.r-np-card__title {
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
  line-height: var(--r-line-height-tight);
}

.r-np-card__caption {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-np-card__actions {
  display: flex;
  gap: var(--r-space-1);
}

.r-np-card__transport {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--r-space-1);
}
</style>
