<script setup lang="ts">
// ScreenshotsTab: responsive grid of 16:9 screenshot thumbnails. Clicking
// a thumbnail opens RCarousel in fullscreen (lightbox) mode with prev/next
// navigation, a thumbnail strip, and keyboard / gamepad arrows.
//
// Per-item affordances are driven by the item fields + props (the parent,
// MediaTab, performs the actions):
//   * edit:     when `editable` and owned, opens its visibility (top-right)
//   * delete:   when `deletable` and the item is owned (top-right, hover)
//   * pin:      when `isPinned` is given (bottom-right, hover)
//   * username: community items (others' public shots) show an owner chip
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import MediaPinButton from "@/components/GameDetails/MediaPinButton.vue";
import PublicBadge from "@/components/shared/PublicBadge.vue";
import { RAvatar, RButton, RCarousel } from "@/lib";
import { userAvatarUrl } from "@/utils/userAvatar";

defineOptions({ inheritAttrs: false });

// `id` is present for filesystem-backed screenshots (user-uploaded or per-ROM);
// scraped screenshots carry just a URL and are read-only.
// `isOwn`/`isPublic`/`username` only matter for the per-user community grids.
export type ScreenshotItem = {
  url: string;
  pinKey: string;
  id?: number | undefined;
  isOwn?: boolean | undefined;
  isPublic?: boolean | undefined;
  username?: string | undefined;
  userId?: number | null | undefined;
  userAvatarPath?: string | null | undefined;
  userUpdatedAt?: string | null | undefined;
};

const props = defineProps<{
  screenshots: ScreenshotItem[];
  deletable?: boolean;
  editable?: boolean;
  isPinned?: ((key: string) => boolean) | undefined;
}>();
const emit = defineEmits<{
  edit: [shot: ScreenshotItem];
  delete: [id: number];
  "toggle-pin": [key: string];
}>();

const { t } = useI18n();

// RCarousel consumes a flat list of image URLs.
const urls = computed(() => props.screenshots.map((s) => s.url));

const lightboxIndex = ref(0);
const lightboxOpen = ref(false);

function open(index: number) {
  lightboxIndex.value = index;
  lightboxOpen.value = true;
}
function close() {
  lightboxOpen.value = false;
}

// `isOwn` undefined (per-ROM shared screenshots) counts as owned/deletable.
function canDelete(shot: ScreenshotItem): boolean {
  return Boolean(props.deletable) && shot.id != null && shot.isOwn !== false;
}
function canEdit(shot: ScreenshotItem): boolean {
  return Boolean(props.editable) && shot.id != null && shot.isOwn === true;
}
</script>

<template>
  <section class="r-det-shots">
    <div
      v-for="(shot, i) in screenshots"
      :key="shot.pinKey"
      class="r-det-shots__cell r-asset-fade"
      :style="{ '--asset-fade-i': i }"
    >
      <button
        type="button"
        class="r-det-shots__item"
        :aria-label="t('rom.screenshot-num-open', { n: i + 1 })"
        @click="open(i)"
      >
        <img
          :src="shot.url"
          :alt="t('rom.screenshot-num', { n: i + 1 })"
          loading="lazy"
        />
      </button>

      <!-- Owner chip for community (others' public) screenshots -->
      <div v-if="shot.username" class="r-det-shots__owner">
        <RAvatar
          :image="
            userAvatarUrl({
              userId: shot.userId,
              avatarPath: shot.userAvatarPath,
              updatedAt: shot.userUpdatedAt,
            })
          "
          size="16"
        />
        <span>{{ shot.username }}</span>
      </div>

      <PublicBadge
        v-else-if="canEdit(shot) && shot.isPublic"
        class="r-det-shots__badge"
      />

      <div class="r-det-shots__actions">
        <RButton
          v-if="canEdit(shot)"
          icon="mdi-pencil-outline"
          size="small"
          variant="flat"
          color="primary"
          :aria-label="t('rom.edit-screenshot')"
          :tooltip="t('rom.edit-screenshot')"
          @click="emit('edit', shot)"
        />
        <RButton
          v-if="canDelete(shot)"
          icon="mdi-delete"
          size="small"
          variant="flat"
          color="romm-red"
          :aria-label="t('rom.screenshot-num-delete', { n: i + 1 })"
          :tooltip="t('common.delete')"
          @click="emit('delete', shot.id!)"
        />
      </div>

      <MediaPinButton
        v-if="isPinned"
        class="r-det-shots__pin"
        :pinned="isPinned(shot.pinKey)"
        @toggle="emit('toggle-pin', shot.pinKey)"
      />
    </div>
  </section>

  <RCarousel
    v-if="lightboxOpen"
    v-model="lightboxIndex"
    :items="urls"
    fullscreen
    show-thumbnails
    :aria-label="t('rom.screenshots')"
    @close="close"
  >
    <template #default="{ item, index }">
      <img :src="item" :alt="t('rom.screenshot-num', { n: index + 1 })" />
    </template>
    <template #thumbnail="{ item, index }">
      <img :src="item" :alt="t('rom.screenshot-num-thumb', { n: index + 1 })" />
    </template>
  </RCarousel>
</template>

<style scoped>
.r-det-shots {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 10px;
  /* Horizontal padding gives the hover-scale (1.02) + drop shadow
     room to render past the leftmost / rightmost thumbnail before
     the overview's scroll container clips them (it has `overflow-y:
     auto`, which clips on X too per the CSS spec). */
  padding: 6px 6px 4px;
}

.r-det-shots__cell {
  position: relative;
}

.r-det-shots__item {
  display: block;
  width: 100%;
  aspect-ratio: 16 / 9;
  border: 0;
  padding: 0;
  border-radius: 6px;
  overflow: hidden;
  background: var(--r-color-cover-placeholder);
  cursor: pointer;
  transition:
    transform var(--r-motion-fast) var(--r-motion-ease-out),
    box-shadow var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-det-shots__item:hover {
  transform: scale(1.02);
  box-shadow: 0 8px 24px color-mix(in srgb, black 35%, transparent);
}
.r-det-shots__item:active {
  transform: scale(0.99);
}
.r-det-shots__item img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

/* Action cluster, top-right, revealed on cell hover / focus-within.
   Stays visible on touch/pad (no hover) so it's reachable there. */
.r-det-shots__actions {
  position: absolute;
  top: 6px;
  inset-inline-end: 6px;
  display: flex;
  gap: 4px;
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-det-shots__pin {
  position: absolute;
  inset-inline-end: 6px;
  bottom: 6px;
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-det-shots__cell:hover .r-det-shots__actions,
.r-det-shots__cell:focus-within .r-det-shots__actions,
.r-det-shots__cell:hover .r-det-shots__pin,
.r-det-shots__cell:focus-within .r-det-shots__pin {
  opacity: 1;
}
/* No hover to reveal them with at phone and tablet widths. */
html[data-bp~="sm-and-down"] .r-det-shots__actions,
html[data-bp~="sm-and-down"] .r-det-shots__pin {
  opacity: 1;
}

/* Owner chip (community), bottom-left, always visible. */
.r-det-shots__owner {
  position: absolute;
  inset-inline-start: 6px;
  bottom: 6px;
  display: flex;
  align-items: center;
  gap: 4px;
  /* Leaves the bottom-right corner to the pin. */
  max-width: calc(100% - 52px);
  padding-block: 2px;
  padding-inline: 2px 8px;
  border-radius: 999px;
  background: var(--r-color-overlay-scrim-strong);
  color: var(--r-color-overlay-fg);
  font-size: 11px;
  font-weight: var(--r-font-weight-medium);
}
.r-det-shots__owner span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* "Shared" badge for owned public screenshots, top-left, always visible. */
.r-det-shots__badge {
  position: absolute;
  top: 6px;
  inset-inline-start: 6px;
}
</style>
