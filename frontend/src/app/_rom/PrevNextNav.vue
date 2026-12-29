<script setup lang="ts">
// PrevNextNav: step to the previous / next game without going back to
// the gallery.
//
// Order comes from the gallery store's `romIdIndex`, so it always matches
// what the gallery the user came from is showing (search term, filters,
// order-by, grouping).
//
// Two conditions gate the arrows, and both are needed. The ROM has to be
// in that list, and the user has to have arrived from the gallery that
// built it (see useGalleryProvenance): the store keeps its index alive
// after the gallery is left, so membership alone would hand a stale list
// to a ROM opened from Home, Activity or a scan result.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";
import { useGalleryProvenance } from "@/app/composables/useGalleryProvenance";
import { ROUTES } from "@/app/plugins/router";
import storeGalleryRoms from "@/app/stores/galleryRoms";
import { RButton } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  romId: number;
}>();

// Slot content (the cover, on mobile) sits between the two arrows and still
// renders when there is no list to step through.
defineSlots<{
  default?(): unknown;
}>();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const galleryRoms = storeGalleryRoms();
const { enteredFromGallery } = useGalleryProvenance();

const position = computed(() =>
  enteredFromGallery.value ? galleryRoms.romIdIndex.indexOf(props.romId) : -1,
);

const visible = computed(
  () => position.value >= 0 && galleryRoms.romIdIndex.length > 1,
);

const prevPosition = computed(() =>
  position.value > 0 ? position.value - 1 : null,
);
const nextPosition = computed(() =>
  position.value >= 0 && position.value < galleryRoms.romIdIndex.length - 1
    ? position.value + 1
    : null,
);

// The neighbour's title, when its gallery window happens to be loaded.
// Turns the icon-only buttons into "where am I going" affordances; falls
// back to the generic label whenever the window isn't in cache.
function tooltipFor(position: number | null, fallback: string): string {
  if (position === null) return fallback;
  const rom = galleryRoms.getRomAt(position);
  return rom?.name || rom?.fs_name_no_ext || fallback;
}

const prevTooltip = computed(() =>
  tooltipFor(prevPosition.value, t("rom.previous-game")),
);
const nextTooltip = computed(() =>
  tooltipFor(nextPosition.value, t("rom.next-game")),
);

function go(position: number | null) {
  if (position === null) return;
  void router.push({
    name: ROUTES.ROM,
    params: { rom: galleryRoms.romIdIndex[position] },
    // Keep `?tab=` and friends so stepping through a list doesn't drop
    // the user back to Overview on every hop.
    query: route.query,
  });
}
</script>

<template>
  <div
    v-if="visible || $slots.default"
    class="prev-next-nav"
    :class="{ 'prev-next-nav--around': $slots.default }"
  >
    <RButton
      v-if="visible"
      variant="outlined"
      size="small"
      density="compact"
      icon="mdi-chevron-left"
      :disabled="prevPosition === null"
      :aria-label="t('rom.previous-game')"
      :tooltip="prevTooltip"
      tooltip-location="top"
      @click="go(prevPosition)"
    />
    <slot />
    <RButton
      v-if="visible"
      variant="outlined"
      size="small"
      density="compact"
      icon="mdi-chevron-right"
      :disabled="nextPosition === null"
      :aria-label="t('rom.next-game')"
      :tooltip="nextTooltip"
      tooltip-location="top"
      @click="go(nextPosition)"
    />
  </div>
</template>

<style scoped>
.prev-next-nav {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
/* Reaches out to the screen edges so each arrow centres in the gap between the
   slot content (the cover) and the edge. */
.prev-next-nav--around {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  justify-items: center;
  gap: 0;
  margin-inline: calc(-1 * var(--r-row-pad));
}
.prev-next-nav--around :slotted(*) {
  grid-column: 2;
}
</style>
