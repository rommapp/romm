<script setup lang="ts">
// AnniversaryWidget: games released on today's date in an earlier year, one at
// a time, with arrows to page through the rest. It reads the shared rom list a
// page at a time, so a card costs a page rather than the whole day.
//
// `anniversaryQuery` reads the client's own clock, so "today" is the date in
// front of the user and no timezone offset can reach it.
import { useIntervalFn } from "@vueuse/core";
import { computed, nextTick, onMounted, ref } from "vue";
import type { ComponentPublicInstance, Ref } from "vue";
import { useI18n } from "vue-i18n";
import CachedPlatformIcon from "@/components/shared/CachedPlatformIcon.vue";
import GameCover from "@/components/shared/GameCover.vue";
import { useUISettings } from "@/composables/useUISettings";
import { RButton } from "@/lib";
import { ROUTES } from "@/plugins/router";
import romApi from "@/services/api/rom";
import { NO_SIDECARS } from "@/stores/galleryRoms";
import type { SimpleRom } from "@/stores/roms";
import { focusFromInput } from "@/utils/autofocus";
import { anniversaryQuery, releaseYear } from "@/utils/time";
import WidgetCard from "./WidgetCard.vue";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const { groupRoms } = useUISettings();

// A Home page can sit open across local midnight, and the card is pinned to a
// date, so the day it was loaded for is compared against the clock.
const DAY_ROLLOVER_CHECK_MS = 60_000;

// More cards than anyone clicks through in a sitting, so one request usually
// covers the whole visit.
const PAGE_SIZE = 24;

// Accumulated a page at a time, so paging back is always in memory and only
// moving past the end fetches.
const roms = ref<SimpleRom[]>([]);
const total = ref(0);
const loadedDay = ref("");
// Bumped by every load, so a response that lands after a newer load started
// is dropped rather than committed.
let generation = 0;
// The day's ordered ids, from the first request, so later pages load by id
// without the backend grouping the day again.
let dayIds: number[] = [];
let nextIdIndex = 0;
const index = ref(0);
const loading = ref(false);
const paging = ref(false);
const failed = ref(false);
const prevBtn = ref<ComponentPublicInstance | null>(null);
const nextBtn = ref<ComponentPublicInstance | null>(null);

const current = computed<SimpleRom | null>(
  () => roms.value[index.value] ?? null,
);

const title = computed(
  () => current.value?.name || current.value?.fs_name || "",
);

const atStart = computed(() => index.value <= 0);
const atEnd = computed(() => index.value >= total.value - 1);

// The query already excludes the viewer's current year; this keeps a client
// whose clock disagrees with the server's from rendering "0 years ago".
const yearsAgo = computed(() => {
  const released = releaseYear(current.value?.metadatum?.first_release_date);
  if (!released) return null;
  const years = new Date().getFullYear() - released;
  return years >= 1 ? years : null;
});

// A day without anniversaries hides the card, but the component stays mounted
// so the rollover check can bring it back.
const visible = computed(
  () => loading.value || failed.value || current.value !== null,
);

function btnEl(btn: Ref<ComponentPublicInstance | null>): HTMLElement | null {
  return (btn.value?.$el as HTMLElement | undefined) ?? null;
}

function dayKey(date: Date): string {
  return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`;
}

/** Drops the day's games, which hides the card unless the load failed. */
function showEmptyDay() {
  dayIds = [];
  nextIdIndex = 0;
  roms.value = [];
  total.value = 0;
  index.value = 0;
  loading.value = false;
}

async function load() {
  const today = new Date();
  loadedDay.value = dayKey(today);
  const gen = ++generation;
  // A page request from an older load can no longer clear this flag.
  paging.value = false;

  const query = anniversaryQuery(today);
  if (!query) {
    // 1 January, which the helper refuses: there is nothing to ask for.
    showEmptyDay();
    failed.value = false;
    return;
  }

  loading.value = true;
  try {
    const { data } = await romApi.getRoms({
      releasedDays: query.days,
      releasedBeforeYear: query.beforeYear,
      orderBy: "first_release_date",
      orderDir: "asc",
      limit: PAGE_SIZE,
      groupByMetaId: groupRoms.value,
      ...NO_SIDECARS,
      withRomIdIndex: true,
    });
    // A request spanning midnight can land after the rollover's. Committing it
    // would pin the card to yesterday until the next rollover, a day away.
    if (gen !== generation) return;
    dayIds = data.rom_id_index;
    nextIdIndex = data.items.length;
    roms.value = data.items;
    total.value = dayIds.length;
    index.value = 0;
    failed.value = false;
    loading.value = false;
  } catch {
    if (gen !== generation) return;
    // Failures show in the card's own copy rather than the snackbar stack.
    showEmptyDay();
    failed.value = true;
    // Leave the day unclaimed so the rollover check retries it. Claimed, a
    // single failed request would hold the error copy until local midnight.
    loadedDay.value = "";
  }
}

/** Appends the next page, leaving the current card alone if it fails. */
async function loadNextPage() {
  // While the day reloads, the ids still belong to the previous day.
  if (paging.value || loading.value) return;
  const ids = dayIds.slice(nextIdIndex, nextIdIndex + PAGE_SIZE);
  if (!ids.length) return;
  const gen = generation;

  paging.value = true;
  try {
    const { data } = await romApi.getRoms({ romIds: ids });
    if (gen !== generation) return;
    // Hidden or deleted ids come back missing, so the next page starts after
    // the ids asked for rather than the cards received.
    nextIdIndex += ids.length;
    roms.value = [...roms.value, ...data.items];
  } catch {
    // The card on screen is still good, and the arrow stays live to retry.
  } finally {
    if (gen === generation) paging.value = false;
  }
}

async function step(delta: number) {
  const target = index.value + delta;
  if (target < 0 || target >= total.value) return;

  const back = delta < 0;
  const moved = back ? prevBtn : nextBtn;
  const other = back ? nextBtn : prevBtn;
  const hadFocus = document.activeElement === btnEl(moved);

  if (target >= roms.value.length) {
    await loadNextPage();
    // Stay put when the page didn't land, rather than blanking the card.
    if (target >= roms.value.length) return;
  }

  index.value = target;

  // Reaching an end disables the arrow that got you there, which pulls focus to
  // <body>; hand it to the arrow that still works.
  if (hadFocus && (back ? atStart.value : atEnd.value)) {
    await nextTick();
    focusFromInput(btnEl(other));
  }
}

onMounted(load);

useIntervalFn(() => {
  if (dayKey(new Date()) !== loadedDay.value) void load();
}, DAY_ROLLOVER_CHECK_MS);
</script>

<template>
  <WidgetCard
    v-if="visible"
    :title="t('home.widget-anniversaries')"
    :loading="loading"
  >
    <template #action>
      <div class="r-widget-anniv__nav">
        <RButton
          ref="prevBtn"
          variant="text"
          size="x-small"
          icon="mdi-chevron-left"
          :disabled="atStart"
          :tooltip="t('home.widget-anniversaries-prev')"
          :aria-label="t('home.widget-anniversaries-prev')"
          @click="step(-1)"
        />
        <RButton
          ref="nextBtn"
          variant="text"
          size="x-small"
          icon="mdi-chevron-right"
          :disabled="atEnd"
          :loading="paging"
          :tooltip="t('home.widget-anniversaries-next')"
          :aria-label="t('home.widget-anniversaries-next')"
          @click="step(1)"
        />
      </div>
    </template>
    <router-link
      v-if="current"
      class="r-widget-anniv__body"
      :to="{ name: ROUTES.ROM, params: { rom: current.id } }"
    >
      <GameCover
        :rom="current"
        :title="title"
        :identified="current.is_identified"
        class="r-widget-anniv__cover"
        responsive
      />
      <div class="r-widget-anniv__info">
        <div class="r-widget-anniv__name" dir="auto">{{ title }}</div>
        <div class="r-widget-anniv__platform">
          <CachedPlatformIcon
            :slug="current.platform_slug"
            :name="current.platform_display_name"
            :size="14"
          />
          <span class="r-widget-anniv__platform-name" dir="auto">
            {{ current.platform_display_name }}
          </span>
        </div>
        <div class="r-widget-anniv__meta">
          <span v-if="yearsAgo">
            {{ t("home.widget-anniversaries-years", { count: yearsAgo }) }}
          </span>
          <span v-if="total > 1" class="r-widget-anniv__position">
            {{ index + 1 }} / {{ total }}
          </span>
        </div>
      </div>
    </router-link>
    <div v-else class="r-widget-anniv__error">
      {{ t("home.widget-anniversaries-error") }}
    </div>
  </WidgetCard>
</template>

<style scoped>
.r-widget-anniv__nav {
  display: flex;
  align-items: center;
  gap: 2px;
}

.r-widget-anniv__body {
  display: flex;
  gap: 10px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: inherit;
  text-decoration: none;
  border-radius: var(--r-radius-sm);
}

/* Fixed height, natural width, so the cover renders at its image's true aspect
   (GameCover measures it), matching the gallery. The descendant selector
   outweighs GameCover's base `width: 100%` so width can follow the ratio. */
.r-widget-anniv__body .r-widget-anniv__cover {
  height: 70px;
  width: auto;
  flex-shrink: 0;
  --r-cover-radius: var(--r-radius-sm);
}

.r-widget-anniv__info {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.r-widget-anniv__name {
  /* dir="auto" text keeps the alignment of the surrounding layout. */
  text-align: var(--r-start-side);
  font-size: 12.5px;
  font-weight: var(--r-font-weight-semibold);
  line-height: 1.2;
  color: var(--r-color-fg);
  /* Clamped at 2 lines, like RandomPick, so the rail's heights stay in step. */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}

/* Hover is gated to pointer modalities so a parked cursor doesn't compete with
   the focused element under keyboard / gamepad. */
html:not([data-input="pad"]) .r-widget-anniv__body:hover .r-widget-anniv__name,
.r-widget-anniv__body:focus-visible .r-widget-anniv__name {
  color: var(--r-color-brand-primary);
}

.r-widget-anniv__platform {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  font-size: 11px;
  color: var(--r-color-fg-muted);
}

.r-widget-anniv__platform-name {
  text-align: var(--r-start-side);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-widget-anniv__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: auto;
  font-size: 11px;
  color: var(--r-color-fg-muted);
  font-variant-numeric: tabular-nums;
}

.r-widget-anniv__position {
  margin-inline-start: auto;
  color: var(--r-color-fg-faint);
}

.r-widget-anniv__error {
  font-size: 12px;
  color: var(--r-color-fg-faint);
  margin-top: auto;
}
</style>
