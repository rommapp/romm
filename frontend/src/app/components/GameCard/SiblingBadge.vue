<script setup lang="ts">
// SiblingBadge: gallery overlay that exposes a ROM's grouped sibling
// versions. Visible only when `groupRoms` is on (the gallery is showing
// one card per sibling group); with grouping off every version is its
// own card and the chip would be redundant noise.
//
// Behaviour:
//   * Chip shows the total version count (this rom + its siblings).
//   * Hover or click opens a menu listing every version; each entry is
//     a router-link to that sibling's detail page. The current rom is
//     marked as the active row (radio-like) so the user can see which
//     one they're looking at.
//   * Click on the chip itself doesn't navigate: the rom's card
//     already handles its own click; the chip is a popover trigger only.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useUISettings } from "@/app/composables/useUISettings";
import type { SimpleRom } from "@/app/stores/roms";
import { toBrowserLocale } from "@/app/utils";
import { formatPlaytime } from "@/app/utils/time";
import { RIcon, RMenu, RMenuItem } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    rom: SimpleRom;
    /** Layout direction. Mirrors GameActionButton's `orientation` prop:
     *  `vertical` stacks icon over count (the GameCard cover-overlay
     *  default: fits the right-side column of badges), `horizontal`
     *  places them side-by-side (used inline in list rows where the
     *  badge sits next to the title). */
    orientation?: "horizontal" | "vertical";
  }>(),
  { orientation: "vertical" },
);

const { locale, t } = useI18n();
const { groupRoms } = useUISettings();

// Menu-open state: exposed to the parent surface via the
// `.sibling-badge--pinned` class on the chip, so the GameCard can keep
// its hover chrome painted while the version list is open (same
// "pinned" pattern GameActionButton uses for `more` / `status` menus).
const menuOpen = ref(false);

// The scan socket (`scan:scanning_rom`) emits roms with `sibling_roms`
// stripped from the payload, so it can be undefined here even though the
// type marks it required. Default to an empty list: otherwise reading
// `.length`/`.map` throws while a scan streams roms and `groupRoms` is on.
// REST payloads always include it (possibly empty).
const siblings = computed(() => props.rom.sibling_roms ?? []);

const visible = computed(
  () => groupRoms.value === true && siblings.value.length > 0,
);

const totalCount = computed(() => siblings.value.length + 1);

const tooltipText = computed(() =>
  t("rom.versions-count", { n: totalCount.value }),
);

// `[rom, ...siblings]` mirrors the order v1's VersionSwitcher uses. The
// current rom always leads so the user immediately reads "the one I'm
// looking at" before the alternates. `main` flags the user-marked
// default version: read off `rom_user` for this rom and off the
// per-sibling `is_main_sibling` field for the rest (the backend
// resolves it from the request user's RomUser). `playtime` is null for a
// version the user has not played.
const versions = computed(() => [
  {
    id: props.rom.id,
    label: props.rom.fs_name_no_ext,
    current: true,
    main: props.rom.rom_user?.is_main_sibling === true,
    playtime: playtimeOf(props.rom.rom_user?.play_time_ms),
  },
  ...siblings.value.map((s) => ({
    id: s.id,
    label: s.fs_name_no_ext,
    current: false,
    main: s.is_main_sibling === true,
    playtime: playtimeOf(s.play_time_ms),
  })),
]);

function playtimeOf(ms: number | undefined): string | null {
  return formatPlaytime((ms ?? 0) / 1000, toBrowserLocale(locale.value));
}

const mainTooltip = computed(() => t("rom.default-version"));

// Prevent the parent card's `router-link` from intercepting clicks on
// the chip / menu: without this the gallery would navigate to the
// current rom instead of opening the menu.
function stopCard(e: Event) {
  e.stopPropagation();
}
</script>

<template>
  <RMenu
    v-if="visible"
    v-model="menuOpen"
    location="bottom end"
    :offset="6"
    :open-on-hover="true"
  >
    <template #activator="{ props: activatorProps }">
      <button
        v-bind="activatorProps"
        type="button"
        class="sibling-badge"
        :class="[
          `sibling-badge--${orientation}`,
          { 'sibling-badge--pinned': menuOpen },
        ]"
        :title="tooltipText"
        :aria-label="tooltipText"
        @click="stopCard"
        @mousedown="stopCard"
      >
        <RIcon icon="mdi-card-multiple-outline" size="13" />
        <span class="sibling-badge__count">{{ totalCount }}</span>
      </button>
    </template>

    <RMenuItem
      v-for="v in versions"
      :key="v.id"
      :to="`/rom/${v.id}`"
      :variant="v.current ? 'active' : 'default'"
      :icon="v.current ? 'mdi-check' : undefined"
      :label="v.label"
    >
      <template v-if="v.main || v.playtime" #append>
        <span v-if="v.playtime" class="sibling-badge__playtime">
          {{ v.playtime }}
        </span>
        <RIcon
          v-if="v.main"
          icon="mdi-bookmark-box"
          size="14"
          class="sibling-badge__main"
          :aria-label="mainTooltip"
        />
      </template>
    </RMenuItem>
  </RMenu>
</template>

<style scoped>
/* Vertical pill: same visual idiom as `GameActionButton` with
   `orientation="vertical"` (icon stacked over the count) so the
   sibling badge reads as a sibling of the status badge in the
   right-side column. Positioning lives on the consuming surface
   (GameCard pins it via `:deep(.sibling-badge)`). */
.sibling-badge {
  appearance: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 2px;
  min-width: 28px;
  padding: 5px 4px;
  background: var(--r-color-overlay-scrim-soft);
  border: 1px solid var(--r-color-overlay-border);
  border-radius: var(--r-radius-pill);
  color: var(--r-color-overlay-fg);
  font-family: inherit;
  font-size: 10px;
  font-weight: var(--r-font-weight-semibold);
  line-height: 1;
  cursor: pointer;
  backdrop-filter: blur(6px);
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    border-color var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}
.sibling-badge--vertical {
  flex-direction: column;
}
.sibling-badge--horizontal {
  flex-direction: row;
  gap: 4px;
  padding: 4px 8px;
}
.sibling-badge:hover,
.sibling-badge--pinned {
  background: var(--r-color-overlay-scrim-strong);
  border-color: var(--r-color-overlay-border-strong);
}

.sibling-badge__count {
  display: inline-block;
  min-width: 1ch;
  text-align: center;
}

.sibling-badge__playtime {
  padding-inline-start: var(--r-space-3);
  color: var(--r-color-fg-muted);
  font-variant-numeric: tabular-nums;
}
.sibling-badge__main {
  color: var(--r-color-brand-accent);
}
</style>
