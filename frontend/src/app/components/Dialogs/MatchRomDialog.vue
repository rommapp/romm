<script setup lang="ts">
// MatchRomDialog: manual metadata match flow. The shell owns search +
// filters + the update API call; the actual "pick a match → pick a
// cover → optional rename" step is delegated to one of two body
// variants (see `components/MatchRom/`): grid (cards + overlay) or
// list (master/detail). The variant is switchable at runtime via the
// segmented control in the toolbar, mirroring the gallery's
// grid/list toggle.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import MatchRomBodyGrid from "@/app/components/MatchRom/MatchRomBodyGrid.vue";
import MatchRomBodyList from "@/app/components/MatchRom/MatchRomBodyList.vue";
import MatchRomProviderFilter from "@/app/components/MatchRom/MatchRomProviderFilter.vue";
import type {
  ConfirmPayload,
  MatchVariant,
  SourceName,
} from "@/app/components/MatchRom/types";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { useIsAlive } from "@/app/composables/useIsAlive";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import storeHeartbeat from "@/app/stores/heartbeat";
import type { SimpleRom, SearchRom } from "@/app/stores/roms";
import {
  RButton,
  RDialog,
  RIcon,
  RSelect,
  RSegmentedControl,
  RSpinner,
  RTextField,
} from "@/lib";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";

defineOptions({ inheritAttrs: false });

type MatchSourceName = Exclude<SourceName, "SteamGridDB">;

type SourceFilter = {
  name: MatchSourceName;
  label: string;
  logo: string;
  enabled: boolean;
  active: boolean;
};

const { t } = useI18n();
const { lgAndUp } = useBreakpoint();
const show = ref(false);
const rom = ref<SimpleRom | null>(null);
const searching = ref(false);
// In-flight flag for the post-pick `updateRom` call. v1 leaned on the
// global `showLoadingDialog` event for feedback, but v2 has no listener
// for it, so the dialog used to close instantly and the user had no
// idea the network call was running. Keeping the dialog open with a
// spinner overlay matches the v2 pattern (inline loading, §VI.B).
const matching = ref(false);
const searchText = ref("");
const searchBy = ref<"Name" | "ID">("Name");
const searched = ref(false);
const matchedRoms = ref<SearchRom[]>([]);
const snackbar = useSnackbar();
const heartbeat = storeHeartbeat();
const { applyRomWrite } = useRomSync();

// Active body variant: the toolbar selector toggles between the
// gallery-style grid and the master/detail list, mirroring the
// gallery's own layout switcher vocabulary.
const variant = ref<MatchVariant>("grid");

const variantItems = computed<
  Array<{
    id: MatchVariant;
    icon: string;
    ariaLabel: string;
    title: string;
  }>
>(() => [
  {
    id: "grid",
    icon: "mdi-view-grid-outline",
    ariaLabel: t("rom.match-rom-grid-label"),
    title: t("rom.match-rom-grid-title"),
  },
  {
    id: "list",
    icon: "mdi-view-list",
    ariaLabel: t("rom.match-rom-list-label"),
    title: t("rom.match-rom-list-title"),
  },
]);

const variantComponent = computed(() =>
  variant.value === "list" ? MatchRomBodyList : MatchRomBodyGrid,
);

const isIGDBFiltered = ref(true);
const isMobyFiltered = ref(true);
const isSSFiltered = ref(true);
const isFlashpointFiltered = ref(true);
const isDemozooFiltered = ref(true);
const isLaunchboxFiltered = ref(true);
const isLibretroFiltered = ref(true);
const isSteamFiltered = ref(true);
const isGogFiltered = ref(true);
const isIfdbFiltered = ref(true);

const sourceFilters = computed<SourceFilter[]>(() => [
  {
    name: "IGDB",
    label: "IGDB",
    logo: "/assets/scrapers/igdb.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.IGDB_API_ENABLED,
    active: isIGDBFiltered.value,
  },
  {
    name: "Mobygames",
    label: "MobyGames",
    logo: "/assets/scrapers/moby.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.MOBY_API_ENABLED,
    active: isMobyFiltered.value,
  },
  {
    name: "Screenscraper",
    label: "Screenscraper",
    logo: "/assets/scrapers/ss.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.SS_API_ENABLED,
    active: isSSFiltered.value,
  },
  {
    name: "Launchbox",
    label: "Launchbox",
    logo: "/assets/scrapers/launchbox.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.LAUNCHBOX_API_ENABLED,
    active: isLaunchboxFiltered.value,
  },
  {
    name: "Flashpoint",
    label: "Flashpoint",
    logo: "/assets/scrapers/flashpoint.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.FLASHPOINT_API_ENABLED,
    active: isFlashpointFiltered.value,
  },
  {
    name: "Demozoo",
    label: "Demozoo",
    logo: "/assets/scrapers/demozoo.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.DEMOZOO_API_ENABLED,
    active: isDemozooFiltered.value,
  },
  {
    name: "Libretro",
    label: "Libretro",
    logo: "/assets/scrapers/libretro.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.LIBRETRO_API_ENABLED,
    active: isLibretroFiltered.value,
  },
  {
    name: "Steam",
    label: "Steam",
    logo: "/assets/scrapers/steam.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.STEAM_API_ENABLED,
    active: isSteamFiltered.value,
  },
  {
    name: "GOG",
    label: "GOG",
    logo: "/assets/scrapers/gog.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.GOG_API_ENABLED,
    active: isGogFiltered.value,
  },
  {
    name: "IFDB",
    label: "IFDB",
    logo: "/assets/scrapers/ifdb.png",
    enabled: !!heartbeat.value.METADATA_SOURCES.IFDB_API_ENABLED,
    active: isIfdbFiltered.value,
  },
]);

function toggleSourceFilter(name: MatchSourceName) {
  const source = sourceFilters.value.find((s) => s.name === name);
  if (!source || !source.enabled) return;
  if (name === "IGDB") isIGDBFiltered.value = !isIGDBFiltered.value;
  else if (name === "Mobygames") isMobyFiltered.value = !isMobyFiltered.value;
  else if (name === "Screenscraper") isSSFiltered.value = !isSSFiltered.value;
  else if (name === "Flashpoint")
    isFlashpointFiltered.value = !isFlashpointFiltered.value;
  else if (name === "Demozoo")
    isDemozooFiltered.value = !isDemozooFiltered.value;
  else if (name === "Launchbox")
    isLaunchboxFiltered.value = !isLaunchboxFiltered.value;
  else if (name === "Libretro")
    isLibretroFiltered.value = !isLibretroFiltered.value;
  else if (name === "Steam") isSteamFiltered.value = !isSteamFiltered.value;
  else if (name === "GOG") isGogFiltered.value = !isGogFiltered.value;
  else if (name === "IFDB") isIfdbFiltered.value = !isIfdbFiltered.value;
}

const filteredMatchedRoms = computed(() =>
  matchedRoms.value.filter(
    (r) =>
      (r.igdb_id && isIGDBFiltered.value) ||
      (r.moby_id && isMobyFiltered.value) ||
      (r.ss_id && isSSFiltered.value) ||
      (r.flashpoint_id && isFlashpointFiltered.value) ||
      (r.launchbox_id && isLaunchboxFiltered.value) ||
      (r.demozoo_id && isDemozooFiltered.value) ||
      (r.libretro_id && isLibretroFiltered.value) ||
      (r.steam_id && isSteamFiltered.value) ||
      (r.gog_id && isGogFiltered.value) ||
      (r.ifdb_id && isIfdbFiltered.value),
  ),
);

const openHandler = (romToSearch: SimpleRom) => {
  rom.value = romToSearch;
  show.value = true;
  matchedRoms.value = [];
  searched.value = false;
  searchText.value = romToSearch.is_identified
    ? (romToSearch.name ?? "")
    : romToSearch.fs_name_no_tags;
};
useEmitterEvent("showMatchRomDialog", openHandler);

const searchRow = ref<HTMLElement | null>(null);

// Only the latest search of the open session may apply its response.
let searchSeq = 0;
const alive = useIsAlive();

async function searchRom() {
  if (!rom.value || searching.value) return;
  const seq = ++searchSeq;

  searchRow.value?.querySelector("input")?.blur();

  searching.value = true;
  try {
    const response = await romApi.searchRom({
      romId: rom.value.id,
      searchTerm: searchText.value,
      searchBy: searchBy.value,
    });
    if (!alive.value || seq !== searchSeq) return;
    matchedRoms.value = response.data;
  } catch (error: unknown) {
    if (!alive.value || seq !== searchSeq) return;
    const axiosErr = error as { response?: { data?: { detail?: string } } };
    snackbar.error(axiosErr.response?.data?.detail ?? t("rom.search-failed"), {
      icon: "mdi-close-circle",
    });
  } finally {
    if (seq === searchSeq) {
      searching.value = false;
      searched.value = true;
    }
  }
}

async function onBodyConfirm(payload: ConfirmPayload) {
  if (!rom.value || matching.value) return;
  matching.value = true;

  const { matchedRom, cover, renameFromSource } = payload;
  rom.value = {
    ...rom.value,
    fs_name: renameFromSource
      ? rom.value.fs_name.replace(rom.value.fs_name_no_tags, matchedRom.name)
      : rom.value.fs_name,
    igdb_id: matchedRom.igdb_id || null,
    ss_id: matchedRom.ss_id || null,
    moby_id: matchedRom.moby_id || null,
    flashpoint_id: matchedRom.flashpoint_id || null,
    launchbox_id: matchedRom.launchbox_id || null,
    demozoo_id: matchedRom.demozoo_id || null,
    libretro_id: matchedRom.libretro_id || null,
    steam_id: matchedRom.steam_id || null,
    gog_id: matchedRom.gog_id || null,
    ifdb_id: matchedRom.ifdb_id || null,
    name: matchedRom.name || null,
    slug: matchedRom.slug || null,
    summary: matchedRom.summary || null,
    url_cover:
      cover?.url_cover ||
      matchedRom.igdb_url_cover ||
      matchedRom.ss_url_cover ||
      matchedRom.moby_url_cover ||
      matchedRom.flashpoint_url_cover ||
      matchedRom.launchbox_url_cover ||
      matchedRom.demozoo_url_cover ||
      matchedRom.libretro_url_cover ||
      matchedRom.steam_url_cover ||
      matchedRom.gog_url_cover ||
      matchedRom.ifdb_url_cover ||
      null,
  };

  if (rom.value.url_cover) {
    rom.value.url_cover = rom.value.url_cover.replace("t_cover_big", "t_1080p");
  }

  try {
    const { data } = await romApi.updateRom({ rom: rom.value, rematch: true });
    snackbar.success(t("rom.rom-updated-successfully"), {
      icon: "mdi-check-bold",
    });
    applyRomWrite(data as SimpleRom);
  } catch (error: unknown) {
    const axiosErr = error as { response?: { data?: { detail?: string } } };
    snackbar.error(axiosErr.response?.data?.detail ?? t("rom.update-failed"), {
      icon: "mdi-close-circle",
    });
  } finally {
    matching.value = false;
    closeDialog();
  }
}

function closeDialog() {
  searchSeq++;
  show.value = false;
  searching.value = false;
  searched.value = false;
  searchBy.value = "Name";
}
</script>

<template>
  <RDialog
    v-model="show"
    class="r-match-dialog"
    icon="mdi-search-web"
    scroll-content
    full-height-on-mobile
    :width="lgAndUp ? 880 : '95vw'"
    height="88vh"
    :persistent="matching"
    cancelable
    :cancel-disabled="matching"
    @close="closeDialog"
  >
    <template #header>
      <div class="r-match__header">
        <span>{{ t("rom.match-rom") }}</span>
        <!-- The file name is the ground truth for a mismatched game, so it
             stays visible while the dialog covers the gallery card. -->
        <span v-if="rom" class="r-match__header-file" :title="rom.fs_name">
          {{ rom.fs_name }}
        </span>
        <!-- Layout switcher: grid vs list, mirroring the gallery's own
             toggle. It lives up here because the header is the one row that
             never reflows as the filters or the search state change. -->
        <RSegmentedControl
          :model-value="variant"
          :items="variantItems"
          variant="segmented"
          :aria-label="t('rom.match-flow-variant')"
          class="r-match__variant"
          @update:model-value="variant = $event"
        />
      </div>
    </template>

    <template #toolbar>
      <div class="r-match__toolbar">
        <div class="r-match__filters r-scroll-hidden">
          <MatchRomProviderFilter
            v-for="f in sourceFilters"
            :key="f.name"
            :name="f.name"
            :label="f.label"
            :logo="f.logo"
            :enabled="f.enabled"
            :active="f.active"
            @toggle="toggleSourceFilter(f.name)"
          />
        </div>

        <div ref="searchRow" class="r-match__search-row">
          <RTextField
            v-model="searchText"
            prefix-label="inline"
            :placeholder="t('common.search')"
            :disabled="searching"
            density="comfortable"
            hide-details
            clearable
            @keyup.enter="searchRom"
          >
            <template #prefix-label>
              <RIcon icon="mdi-magnify" size="14" />
            </template>
          </RTextField>
          <RSelect
            v-model="searchBy"
            :disabled="searching"
            :label="t('rom.match-by-label')"
            variant="outlined"
            density="comfortable"
            hide-details
            :items="[
              { title: t('rom.search-by-id'), value: 'ID' },
              { title: t('rom.search-by-name'), value: 'Name' },
            ]"
            class="r-match__by"
          />
          <RButton
            variant="flat"
            color="primary"
            prepend-icon="mdi-search-web"
            class="r-match__search-btn"
            :loading="searching"
            :disabled="searching"
            @click="searchRom"
          >
            {{ t("common.search") }}
          </RButton>
        </div>
      </div>
    </template>

    <template #content>
      <component
        :is="variantComponent"
        :rom="rom"
        :results="filteredMatchedRoms"
        :searching="searching"
        :searched="searched"
        @confirm="onBodyConfirm"
      />
      <!-- Saving overlay: blurs the whole dialog body, padding included,
           under a centered spinner so the user sees the update is in
           flight. The dialog stays modal (no scrim click / Escape) until
           closeDialog runs in the `finally` of `onBodyConfirm`. -->
      <div
        v-if="matching"
        class="r-match__saving"
        role="status"
        aria-live="polite"
      >
        <RSpinner :size="36" />
        <span class="r-match__saving-label">
          {{ t("rom.updating") }}
        </span>
      </div>
    </template>

    <template #footer>
      <!-- Results count lives here (not the filter row) so appearing after a
           search never reflows the toolbar above. -->
      <div v-if="searched && !searching" class="r-match__results">
        <span>{{ t("rom.results-found") }}</span>
        <span class="r-match__results-count">
          {{ filteredMatchedRoms.length }}
        </span>
      </div>
    </template>
  </RDialog>
</template>

<style scoped>
/* Header: dialog title plus the ROM's file name, which truncates to a
   single line and keeps the full name in the hover title. */
.r-match__header {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.r-match__variant {
  flex-shrink: 0;
}
.r-match__header-file {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-regular);
  color: var(--r-color-fg-muted);
}

/* Anchored to `.r-dialog__body` (made relative below) so the blur reaches
   the body's padding edges instead of stopping at the variant's box. */
.r-match__saving {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  background: color-mix(in srgb, var(--r-color-bg) 30%, transparent);
  backdrop-filter: blur(4px);
  color: var(--r-color-fg);
  z-index: 1;
}

.r-match__saving-label {
  font-size: 13px;
  color: var(--r-color-fg-secondary);
}

.r-match__toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
}

/* One scrolling row of provider chips: on a phone the touch-sized chips fill
   the width, and more providers extend the scroll rather than a second row. */
.r-match__filters {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.r-match__filters > * {
  flex-shrink: 0;
}

.r-match__results {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-pill);
  font-size: 11px;
  color: var(--r-color-fg-secondary);
}
.r-match__results-count {
  padding: 2px 8px;
  background: color-mix(in srgb, var(--r-color-brand-primary) 20%, transparent);
  color: var(--r-color-brand-primary);
  border-radius: var(--r-radius-pill);
  font-weight: var(--r-font-weight-semibold);
}

.r-match__search-row {
  display: grid;
  grid-template-columns: 1fr 140px auto;
  gap: 8px;
  align-items: stretch;
}
/* Grid children default to `min-width: auto`, so each track can't shrink below
   its content's min width. The search field's min width changes when its
   `clear` button appears/disappears (e.g. once a search disables the field),
   which would otherwise steal/return width from the fixed selector track and
   make the name/id selector visibly jump. `min-width: 0` pins the tracks to
   their declared sizes regardless of content. */
.r-match__search-row > * {
  min-width: 0;
}

/* Phones: keep the text field (2/3) and the name/id selector (1/3) on one
   row; the search button drops to its own full-width row below. */
html[data-bp~="xs"] .r-match__search-row {
  grid-template-columns: 2fr 1fr;
}
html[data-bp~="xs"] .r-match__search-btn {
  grid-column: 1 / -1;
}
</style>

<style>
.r-match-dialog .r-dialog__body {
  position: relative;
}
</style>
