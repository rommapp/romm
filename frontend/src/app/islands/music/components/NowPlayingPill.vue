<script setup lang="ts">
// The mini player's top-bar form on phones: the cover in a progress ring plus
// previous, play / pause and next. The cover opens the full card as a sheet.
import { storeToRefs } from "pinia";
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import NowPlayingCard from "@/app/islands/music/components/NowPlayingCard.vue";
import { useMiniPlayerVisible } from "@/app/islands/music/composables/useMiniPlayerVisible";
import { usePlaybackTime } from "@/app/islands/music/composables/usePlaybackTime";
import useSoundtrackPlayer from "@/app/islands/music/store";
import { playerCoverUrl } from "@/app/islands/music/utils/soundtrackTracks";
import { RButton, RMenu, RProgressCircular } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const store = useSoundtrackPlayer();
const { meta, isPlaying, isBuffering, duration, hasPrevious, hasNext } =
  storeToRefs(store);
const visible = useMiniPlayerVisible();
const playbackTime = usePlaybackTime();

const coverUrl = computed(() => playerCoverUrl(meta.value));
const progress = computed(() =>
  duration.value > 0 ? (playbackTime.value / duration.value) * 100 : 0,
);
</script>

<template>
  <div v-if="visible" class="r-np-pill" v-bind="$attrs">
    <RMenu
      :close-on-content-click="false"
      content-class="r-np-sheet"
      sheet-on-mobile
    >
      <template #activator="{ props: menuProps }">
        <RButton
          v-bind="menuProps"
          :icon="true"
          variant="text"
          class="r-np-pill__cover"
          :aria-label="t('rom.soundtrack-player')"
        >
          <RProgressCircular
            :indeterminate="isBuffering"
            :model-value="progress"
            :size="36"
            :width="2"
            color="primary"
          >
            <img
              :src="coverUrl"
              class="r-np-pill__disc"
              :class="{ 'r-np-pill__disc--spinning': isPlaying }"
              alt=""
            />
          </RProgressCircular>
        </RButton>
      </template>
      <NowPlayingCard />
    </RMenu>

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
      variant="text"
      size="small"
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
  </div>
</template>

<style scoped>
/* Same pill surface as the user menu trigger beside it. */
.r-np-pill {
  display: flex;
  align-items: center;
  height: var(--r-nav-pill-h);
  padding-inline-end: var(--r-space-1);
  background: var(--r-color-surface);
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-pill);
}

.r-np-pill__cover {
  width: 36px !important;
  height: 36px !important;
  border-radius: var(--r-radius-full) !important;
}

.r-np-pill__disc {
  width: 28px;
  height: 28px;
  border-radius: var(--r-radius-full);
  object-fit: cover;
  animation: r-np-pill-spin 8s linear infinite;
  animation-play-state: paused;
}

.r-np-pill__disc--spinning {
  animation-play-state: running;
}

@keyframes r-np-pill-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>

<style>
/* The card brings its own padding and ambient art edge to edge. */
.r-menu__panel.r-np-sheet .r-menu__body {
  padding: 0;
}
</style>
