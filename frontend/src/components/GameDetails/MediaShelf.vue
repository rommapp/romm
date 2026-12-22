<script setup lang="ts">
// MediaShelf: mixed-shape art (a box spine next to a 16:9 screenshot) on a
// shared baseline, each asset keeping its own proportions.
import { computed, reactive, ref, type VNode } from "vue";
import { useI18n } from "vue-i18n";
import MediaPinButton from "@/components/GameDetails/MediaPinButton.vue";
import YoutubeEmbed from "@/components/GameDetails/YoutubeEmbed.vue";
import { RCarousel, RIcon } from "@/lib";
import { claimMedia, releaseMedia } from "@/utils/releaseMedia";

export type MediaShelfItem = {
  key: string;
  label: string;
  url: string;
  isVideo?: boolean;
  /** Still shown in a clip's box until it plays. */
  poster?: string;
  /** Renders a YouTube embed instead of an image or clip; `url` is unused. */
  youtubeId?: string;
  /** Marks the asset with a dot before its caption; the text names the mark. */
  mark?: string;
};

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  items: MediaShelfItem[];
  captions?: boolean;
  compact?: boolean;
  isPinned?: ((key: string) => boolean) | undefined;
  /** The shelf sits in a hidden panel, so embeds pause. */
  suspended?: boolean;
}>();
const emit = defineEmits<{ "toggle-pin": [key: string] }>();
defineSlots<{
  /** Controls on an asset's corner, shown like the pin. */
  actions?: (props: { item: MediaShelfItem }) => unknown;
}>();

const { t } = useI18n();

const images = computed(() =>
  props.items.filter((item) => !item.isVideo && !item.youtubeId),
);

// Lightbox indexes into the image-only list, so map a clicked card to its
// position there (videos are skipped).
const lightboxIndex = ref(0);
const lightboxOpen = ref(false);

function openImage(item: MediaShelfItem) {
  const idx = images.value.findIndex((image) => image.key === item.key);
  if (idx === -1) return;
  lightboxIndex.value = idx;
  lightboxOpen.value = true;
}
function close() {
  lightboxOpen.value = false;
}

// A clip left attached keeps its download open after the card is gone.
function releaseVideo(vnode: VNode) {
  releaseMedia(vnode.el as HTMLMediaElement);
}

// A clip released for another one gets a fresh <video>: poster back, and it
// plays on demand without refetching in the meantime.
const resets = reactive(new Map<string, number>());

// Freeze the box at its pre-play (poster) shape: the clip's own shape arrives
// with its metadata and would resize the row; another shape letterboxes.
function onClipPlay(event: Event, key: string) {
  const video = event.target as HTMLVideoElement;
  claimMedia(video, () => resets.set(key, (resets.get(key) ?? 0) + 1));
  if (video.style.aspectRatio) return;
  const { width, height } = video.getBoundingClientRect();
  // A width held at max-width is the cap, not the poster's shape.
  const capped = width >= parseFloat(getComputedStyle(video).maxWidth) - 0.5;
  if (width && height && !capped) {
    video.style.aspectRatio = `${width} / ${height}`;
  }
}
</script>

<template>
  <section
    v-bind="$attrs"
    class="r-media-shelf"
    :class="{ 'r-media-shelf--compact': compact }"
  >
    <figure
      v-for="(item, i) in items"
      :key="item.key"
      class="r-media-shelf__cell r-asset-fade"
      :style="{ '--asset-fade-i': i }"
    >
      <div class="r-media-shelf__frame">
        <div class="r-media-shelf__stage">
          <YoutubeEmbed
            v-if="item.youtubeId"
            :video-id="item.youtubeId"
            :title="item.label"
            :suspended="suspended"
          />
          <!-- Scraped preview clips ship no caption track. -->
          <!-- eslint-disable-next-line vuejs-accessibility/media-has-caption -->
          <video
            v-else-if="item.isVideo"
            :key="`${item.key}:${resets.get(item.key) ?? 0}`"
            class="r-media-shelf__media r-media-shelf__media--video"
            :src="item.url"
            :poster="item.poster"
            controls
            preload="none"
            @play="onClipPlay($event, item.key)"
            @vue:before-unmount="releaseVideo"
          />
          <button
            v-else
            type="button"
            class="r-media-shelf__btn"
            :aria-label="t('rom.artwork-open', { name: item.label })"
            @click="openImage(item)"
          >
            <img
              class="r-media-shelf__media"
              :src="item.url"
              :alt="item.label"
              loading="lazy"
            />
          </button>
          <div v-if="$slots.actions" class="r-media-shelf__actions">
            <slot name="actions" :item="item" />
          </div>
          <MediaPinButton
            v-if="isPinned"
            class="r-media-shelf__pin"
            :pinned="isPinned(item.key)"
            @toggle="emit('toggle-pin', item.key)"
          />
        </div>
      </div>
      <figcaption v-if="captions" class="r-media-shelf__caption">
        <RIcon
          v-if="item.isVideo || item.youtubeId"
          icon="mdi-play-circle-outline"
          size="13"
        />
        <span
          v-if="item.mark"
          class="r-media-shelf__mark"
          role="img"
          :aria-label="item.mark"
          :title="item.mark"
        />
        {{ item.label }}
      </figcaption>
    </figure>
  </section>

  <RCarousel
    v-if="lightboxOpen"
    v-model="lightboxIndex"
    :items="images"
    fullscreen
    show-thumbnails
    :aria-label="t('rom.artwork')"
    @close="close"
  >
    <template #default="{ item }">
      <img :src="item.url" :alt="item.label" />
    </template>
    <template #thumbnail="{ item }">
      <img :src="item.url" :alt="item.label" />
    </template>
  </RCarousel>
</template>

<style scoped>
.r-media-shelf {
  /* Shared cap on every asset's height and width. */
  --art-h: 232px;
  --art-w: min(28rem, calc(100vw - 4rem));
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 28px 26px;
  padding: 10px 2px 6px;
}
.r-media-shelf--compact {
  --art-h: 168px;
  gap: 20px 18px;
}

/* Never shrink: a squeezed cell would keep the fixed frame height while
   narrowing the asset, so the box would stop matching the artwork's shape. */
.r-media-shelf__cell {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  margin: 0;
  max-width: var(--art-w);
}

/* Fixed height, bottom-aligned: rows hold their shape while lazy images
   arrive, and every asset lands on the same baseline whatever its shape. */
.r-media-shelf__frame {
  display: flex;
  align-items: flex-end;
  justify-content: center;
  height: var(--art-h);
}

/* Shrink-wraps the asset so the pin sits on its corner, not the frame's. */
.r-media-shelf__stage {
  position: relative;
}

.r-media-shelf__btn {
  appearance: none;
  display: block;
  border: 0;
  padding: 0;
  cursor: pointer;
  background: transparent;
  border-radius: var(--r-radius-art);
}

.r-media-shelf__media {
  display: block;
  width: auto;
  height: auto;
  max-width: var(--art-w);
  max-height: var(--art-h);
  border-radius: var(--r-radius-art);
  /* drop-shadow follows the silhouette of transparent PNGs (boxes, logos). */
  filter: drop-shadow(0 12px 20px color-mix(in srgb, black 45%, transparent));
  transition:
    transform var(--r-motion-med) var(--r-motion-ease-out),
    filter var(--r-motion-med) var(--r-motion-ease-out);
}

/* The poster's shape before play (4:3 without one), frozen on play by
   onClipPlay; the backing shows until the poster or first frame paints. */
.r-media-shelf__media--video {
  height: var(--art-h);
  aspect-ratio: auto 4 / 3;
  background: var(--r-color-cover-placeholder);
}

.r-media-shelf__btn:hover .r-media-shelf__media {
  transform: translateY(-6px);
  filter: drop-shadow(0 22px 28px color-mix(in srgb, black 60%, transparent));
}
.r-media-shelf__btn:active .r-media-shelf__media {
  transform: translateY(-2px);
}

.r-media-shelf__pin {
  position: absolute;
  top: 6px;
  right: 6px;
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-media-shelf__actions {
  position: absolute;
  top: 6px;
  left: 6px;
  display: flex;
  gap: var(--r-space-1);
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-media-shelf__actions:empty {
  display: none;
}
.r-media-shelf__cell:hover :is(.r-media-shelf__pin, .r-media-shelf__actions),
.r-media-shelf__cell:focus-within
  :is(.r-media-shelf__pin, .r-media-shelf__actions) {
  opacity: 1;
}
/* No hover to reveal them with at phone and tablet widths. */
html[data-bp~="sm-and-down"] :is(.r-media-shelf__pin, .r-media-shelf__actions) {
  opacity: 1;
}

.r-media-shelf__caption {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  text-align: center;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-media-shelf__mark {
  width: 7px;
  height: 7px;
  border-radius: var(--r-radius-full);
  background: var(--r-color-brand-primary);
  box-shadow: 0 0 0 3px
    color-mix(in srgb, var(--r-color-brand-primary) 22%, transparent);
}
.r-media-shelf__cell:hover .r-media-shelf__caption {
  color: var(--r-color-fg-secondary);
}

html[data-bp~="sm-and-down"] .r-media-shelf {
  --art-h: 168px;
  gap: 22px 18px;
}
html[data-bp~="sm-and-down"] .r-media-shelf--compact {
  --art-h: 128px;
}
</style>
