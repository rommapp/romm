<script setup lang="ts">
// FilterDrawer (v2): gallery filter side panel. v2-native replacement
// for `src/components/Gallery/AppBar/common/FilterDrawer/Base.vue`.
//
// Surface area (matches v1 1:1 so URLs stay compatible):
//   • Tri-state boolean filters: matched / favourites / duplicates /
//     playables / missing / physical / verified / RA, plus owned on Steam
//     for a linked account. Each maps null → "all",
//     true → positive, false → negative.
//   • Optional platform multi-select with an ANY/NONE toggle, the first
//     attribute row (only on Search / Collection views where you can mix
//     platforms).
//   • 11 multi-select filter groups (genres / franchises / collections /
//     companies / age-ratings / regions / languages / tags /
//     player-counts / metadata-providers / statuses): each paired with
//     an AND/OR/NONE logic toggle.
//   • Release year: a decade shortcut over an open-ended year range.
//   • Game length: an open-ended HowLongToBeat main-story range in hours.
//   • Rating and file size: open-ended ranges.
//   • Reset button at the bottom.
//
// Apply is implicit: the URL composable + galleryRoms watcher refresh
// results on every store change. There is no "Apply" button.
//
// Feature composite: knows the galleryFilter store layout and v2
// primitives. Mounted by GalleryShell so it's available everywhere a
// gallery is rendered. The shell controls `modelValue` and forwards
// `showPlatformsFilter`.
import type { Emitter } from "mitt";
import { storeToRefs } from "pinia";
import { computed, inject } from "vue";
import { useI18n } from "vue-i18n";
import PlatformSelect from "@/components/shared/PlatformSelect.vue";
import {
  RButton,
  RDrawer,
  RIcon,
  RSelect,
  RSegmentedControl,
  RTag,
  RTextField,
} from "@/lib";
import storeAuth from "@/stores/auth";
import storeGalleryFilter, {
  MAX_RATING,
  type FilterLogicOperator,
  type PlatformFilterLogic,
} from "@/stores/galleryFilter";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms, { type Platform } from "@/stores/platforms";
import type { Events } from "@/types/emitter";
import { romStatusMap, type PlayingStatus } from "@/utils";
import { METADATA_PROVIDER_FILTER_OPTIONS } from "@/utils/metadataProviders";
import { releaseTypeLabel } from "@/utils/releaseTypes";
import {
  decadeEnd,
  decadeOfRange,
  listDecades,
  parseYear,
} from "@/utils/releaseYears";
import { NO_STATUS_FILTER } from "@/utils/romStatus";
import NumberField from "./NumberField.vue";
import SizeRangeField from "./SizeRangeField.vue";

defineOptions({ inheritAttrs: false });

interface Props {
  modelValue: boolean;
  /** Show the platforms multi-select. False on single-platform views. */
  showPlatformsFilter?: boolean;
}

withDefaults(defineProps<Props>(), {
  showPlatformsFilter: false,
});

const emit = defineEmits<{
  (e: "update:modelValue", value: boolean): void;
}>();

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const filter = storeGalleryFilter();
const auth = storeAuth();
const platformsStore = storePlatforms();
const { filterValuesLoading } = storeToRefs(storeGalleryRoms());
const {
  filterMatched,
  filterFavorites,
  filterDuplicates,
  filterPlayables,
  filterMissing,
  filterPhysical,
  filterOwnedOnSteam,
  filterVerified,
  filterRA,
  filterSaves,
  filterStates,
  filterSoundtrack,
  selectedPlatforms,
  platformsLogic,
  filterGenres,
  selectedGenres,
  genresLogic,
  filterFranchises,
  selectedFranchises,
  franchisesLogic,
  filterCollections,
  selectedCollections,
  collectionsLogic,
  filterCompanies,
  selectedCompanies,
  companiesLogic,
  filterPublishers,
  selectedPublishers,
  publishersLogic,
  filterDevelopers,
  selectedDevelopers,
  developersLogic,
  filterAgeRatings,
  selectedAgeRatings,
  ageRatingsLogic,
  filterRegions,
  selectedRegions,
  regionsLogic,
  filterLanguages,
  selectedLanguages,
  languagesLogic,
  filterPlayerCounts,
  selectedPlayerCounts,
  playerCountsLogic,
  selectedMetadataProviders,
  metadataProvidersLogic,
  filterTags,
  selectedTags,
  tagsLogic,
  filterReleaseTypes,
  selectedReleaseTypes,
  releaseTypesLogic,
  filterStatuses,
  selectedStatuses,
  statusesLogic,
  selectedLengthMinHours,
  selectedLengthMaxHours,
  selectedReleaseYearMin,
  selectedReleaseYearMax,
  selectedRatingMin,
  selectedRatingMax,
  selectedSizeMinBytes,
  selectedSizeMaxBytes,
} = storeToRefs(filter);
const { allPlatforms } = storeToRefs(platformsStore);

// Provider options are a fixed registry (not data-derived like the other
// lists). Items are the provider slugs; `providerTitle` maps each to its
// brand name for display.
const providerItems = computed(() =>
  METADATA_PROVIDER_FILTER_OPTIONS.map((p) => p.value),
);
const providerLabels = new Map(
  METADATA_PROVIDER_FILTER_OPTIONS.map((p) => [p.value, p.title]),
);
const providerTitle = (slug: string): string =>
  providerLabels.get(slug) ?? slug;

// ── Tri-state mapping helpers ──────────────────────────────────
// The RSegmentedControl speaks string ids; the store speaks `boolean | null`.
// One helper makes the binding bidirectional in a few lines.
type TriValue = "all" | "yes" | "no";
function triFor(v: boolean | null): TriValue {
  if (v === true) return "yes";
  if (v === false) return "no";
  return "all";
}
function triToBool(v: TriValue): boolean | null {
  if (v === "yes") return true;
  if (v === "no") return false;
  return null;
}

interface BoolFilterConfig {
  label: string;
  icon: string;
  yesIcon: string;
  noIcon: string;
  yesAria: string;
  noAria: string;
  // The two-way ref of the underlying `boolean | null`.
  value: { value: boolean | null };
}

const baseBoolFilters: BoolFilterConfig[] = [
  {
    label: t("platform.show-matched"),
    icon: "mdi-link-variant",
    yesIcon: "mdi-link-variant",
    noIcon: "mdi-link-variant-off",
    yesAria: t("platform.show-matched-only"),
    noAria: t("platform.show-unmatched-only"),
    value: filterMatched,
  },
  {
    label: t("platform.show-favorites"),
    icon: "mdi-star",
    yesIcon: "mdi-star",
    noIcon: "mdi-star-outline",
    yesAria: t("platform.show-favorites-only"),
    noAria: t("platform.show-not-favorites-only"),
    value: filterFavorites,
  },
  {
    label: t("platform.show-duplicates"),
    icon: "mdi-content-duplicate",
    yesIcon: "mdi-content-duplicate",
    noIcon: "mdi-checkbox-multiple-blank-outline",
    yesAria: t("platform.show-duplicates-only"),
    noAria: t("platform.show-not-duplicates-only"),
    value: filterDuplicates,
  },
  {
    label: t("platform.show-playables"),
    icon: "mdi-controller",
    yesIcon: "mdi-controller",
    noIcon: "mdi-controller-off",
    yesAria: t("platform.show-playables-only"),
    noAria: t("platform.show-not-playables-only"),
    value: filterPlayables,
  },
  {
    label: t("platform.show-missing"),
    icon: "mdi-file-question-outline",
    yesIcon: "mdi-file-question-outline",
    noIcon: "mdi-file-check-outline",
    yesAria: t("platform.show-missing-only"),
    noAria: t("platform.show-not-missing-only"),
    value: filterMissing,
  },
  {
    label: t("platform.show-physical"),
    icon: "mdi-cube-outline",
    yesIcon: "mdi-cube-outline",
    noIcon: "mdi-cube-off-outline",
    yesAria: t("platform.show-physical-only"),
    noAria: t("platform.show-not-physical-only"),
    value: filterPhysical,
  },
  {
    label: t("platform.show-verified"),
    icon: "mdi-check-decagram",
    yesIcon: "mdi-check-decagram",
    noIcon: "mdi-check-decagram-outline",
    yesAria: t("platform.show-verified-only"),
    noAria: t("platform.show-not-verified-only"),
    value: filterVerified,
  },
  {
    label: t("platform.show-ra"),
    icon: "mdi-trophy",
    yesIcon: "mdi-trophy",
    noIcon: "mdi-trophy-outline",
    yesAria: t("platform.show-ra-only"),
    noAria: t("platform.show-not-ra-only"),
    value: filterRA,
  },
  {
    label: t("platform.has-saves"),
    icon: "mdi-content-save-outline",
    yesIcon: "mdi-content-save-outline",
    noIcon: "mdi-content-save-off-outline",
    yesAria: t("platform.show-saves-only"),
    noAria: t("platform.show-not-saves-only"),
    value: filterSaves,
  },
  {
    label: t("platform.has-states"),
    icon: "mdi-camera-outline",
    yesIcon: "mdi-camera-outline",
    noIcon: "mdi-camera-off-outline",
    yesAria: t("platform.show-states-only"),
    noAria: t("platform.show-not-states-only"),
    value: filterStates,
  },
  {
    label: t("platform.has-soundtrack"),
    icon: "mdi-music-note",
    yesIcon: "mdi-music-note",
    noIcon: "mdi-music-note-off",
    yesAria: t("platform.show-soundtrack-only"),
    noAria: t("platform.show-no-soundtrack-only"),
    value: filterSoundtrack,
  },
];

const ownedOnSteamFilter: BoolFilterConfig = {
  label: t("platform.show-owned-on-steam"),
  icon: "mdi-steam",
  yesIcon: "mdi-steam",
  noIcon: "mdi-minus-circle-outline",
  yesAria: t("platform.show-owned-on-steam-only"),
  noAria: t("platform.show-not-owned-on-steam-only"),
  value: filterOwnedOnSteam,
};

// Only a linked Steam account has a library to filter by. A filter already set
// (from a shared link, say) stays listed so it can be cleared.
const boolFilters = computed(() =>
  auth.user?.steam_id || filterOwnedOnSteam.value !== null
    ? [...baseBoolFilters, ownedOnSteamFilter]
    : baseBoolFilters,
);

function setTri(cfg: BoolFilterConfig, v: TriValue) {
  cfg.value.value = triToBool(v);
}
function triItems(cfg: BoolFilterConfig) {
  return [
    {
      id: "all" as const,
      icon: "mdi-circle-outline",
      ariaLabel: t("platform.show-all"),
      title: t("common.all"),
    },
    {
      id: "yes" as const,
      icon: cfg.yesIcon,
      ariaLabel: cfg.yesAria,
      title: cfg.yesAria,
    },
    {
      id: "no" as const,
      icon: cfg.noIcon,
      ariaLabel: cfg.noAria,
      title: cfg.noAria,
    },
  ];
}

// ── Multi-select sections ──────────────────────────────────────
// One config drives both rendering and the logic toggle. Items come
// from the filter store (populated by galleryRoms when fetching).
interface MultiConfig {
  label: string;
  icon: string;
  items: { value: string[] };
  selected: { value: string[] };
  logic: { value: FilterLogicOperator };
  setLogic: (logic: FilterLogicOperator) => void;
  /** Optional title transformer (Statuses use a friendly label). */
  toTitle?: (raw: string) => string;
  /** Items are a fixed list, not fetched with the filter values. */
  fixedItems?: boolean;
}

const statusTitle = (raw: string): string => {
  if (raw === NO_STATUS_FILTER) return t("rom.status-none");
  const entry = romStatusMap[raw as PlayingStatus];
  return entry ? t(entry.i18nKey) : raw;
};

const multiSections = computed<MultiConfig[]>(() => [
  {
    label: t("platform.genre"),
    icon: "mdi-shape-outline",
    items: filterGenres,
    selected: selectedGenres,
    logic: genresLogic,
    setLogic: (l) => filter.setGenresLogic(l),
  },
  {
    label: t("platform.franchise"),
    icon: "mdi-bookshelf",
    items: filterFranchises,
    selected: selectedFranchises,
    logic: franchisesLogic,
    setLogic: (l) => filter.setFranchisesLogic(l),
  },
  {
    label: t("platform.collection"),
    icon: "mdi-bookmark-outline",
    items: filterCollections,
    selected: selectedCollections,
    logic: collectionsLogic,
    setLogic: (l) => filter.setCollectionsLogic(l),
  },
  {
    label: t("platform.company"),
    icon: "mdi-domain",
    items: filterCompanies,
    selected: selectedCompanies,
    logic: companiesLogic,
    setLogic: (l) => filter.setCompaniesLogic(l),
  },
  {
    label: t("platform.publisher"),
    icon: "mdi-bank-outline",
    items: filterPublishers,
    selected: selectedPublishers,
    logic: publishersLogic,
    setLogic: (l) => filter.setPublishersLogic(l),
  },
  {
    label: t("platform.developer"),
    icon: "mdi-code-tags",
    items: filterDevelopers,
    selected: selectedDevelopers,
    logic: developersLogic,
    setLogic: (l) => filter.setDevelopersLogic(l),
  },
  {
    label: t("platform.age-rating"),
    icon: "mdi-account-child",
    items: filterAgeRatings,
    selected: selectedAgeRatings,
    logic: ageRatingsLogic,
    setLogic: (l) => filter.setAgeRatingsLogic(l),
  },
  {
    label: t("platform.region"),
    icon: "mdi-earth",
    items: filterRegions,
    selected: selectedRegions,
    logic: regionsLogic,
    setLogic: (l) => filter.setRegionsLogic(l),
  },
  {
    label: t("platform.language"),
    icon: "mdi-translate",
    items: filterLanguages,
    selected: selectedLanguages,
    logic: languagesLogic,
    setLogic: (l) => filter.setLanguagesLogic(l),
  },
  {
    label: t("platform.tag"),
    icon: "mdi-tag-outline",
    items: filterTags,
    selected: selectedTags,
    logic: tagsLogic,
    setLogic: (l) => filter.setTagsLogic(l),
  },
  {
    label: t("platform.release-type"),
    icon: "mdi-shape-plus-outline",
    items: filterReleaseTypes,
    selected: selectedReleaseTypes,
    logic: releaseTypesLogic,
    setLogic: (l) => filter.setReleaseTypesLogic(l),
    toTitle: (raw) => releaseTypeLabel(raw, t),
  },
  {
    label: t("platform.player-count"),
    icon: "mdi-account-group",
    items: filterPlayerCounts,
    selected: selectedPlayerCounts,
    logic: playerCountsLogic,
    setLogic: (l) => filter.setPlayerCountsLogic(l),
  },
  {
    label: t("platform.metadata-provider"),
    icon: "mdi-database-outline",
    items: providerItems,
    selected: selectedMetadataProviders,
    logic: metadataProvidersLogic,
    setLogic: (l) => filter.setMetadataProvidersLogic(l),
    toTitle: providerTitle,
    fixedItems: true,
  },
  {
    label: t("platform.status"),
    icon: "mdi-flag-outline",
    items: filterStatuses,
    selected: selectedStatuses,
    logic: statusesLogic,
    setLogic: (l) => filter.setStatusesLogic(l),
    toTitle: statusTitle,
    fixedItems: true,
  },
]);

const LOGIC_ITEMS = computed(() => [
  {
    id: "any" as const,
    icon: "mdi-set-all",
    ariaLabel: t("platform.match-any-logic"),
    title: t("platform.match-any-logic"),
  },
  {
    id: "all" as const,
    icon: "mdi-set-center",
    ariaLabel: t("platform.match-all-logic"),
    title: t("platform.match-all-logic"),
  },
  {
    id: "none" as const,
    icon: "mdi-set-none",
    ariaLabel: t("platform.match-none-logic"),
    title: t("platform.match-none-logic"),
  },
]);

// ── Platform multi-select ──────────────────────────────────────
const PLATFORM_LOGIC_ITEMS = computed(() =>
  LOGIC_ITEMS.value.filter(
    (item): item is typeof item & { id: PlatformFilterLogic } =>
      item.id !== "all",
  ),
);

const selectedPlatformIds = computed({
  get: () => selectedPlatforms.value.map((p) => p.id),
  set: (ids: number[]) => {
    const looked = ids
      .map((id) => allPlatforms.value.find((p) => p.id === id))
      .filter((p): p is Platform => Boolean(p));
    filter.setSelectedFilterPlatforms(looked);
  },
});

// ── Release year ───────────────────────────────────────────────

const decadeItems = computed(() =>
  listDecades().map((decade) => ({
    title: t("recommendations.reason-decade", [decade]),
    value: decade,
  })),
);

const selectedDecade = computed<number | null>({
  get: () =>
    decadeOfRange(selectedReleaseYearMin.value, selectedReleaseYearMax.value),
  set: (decade) =>
    filter.setSelectedFilterReleaseYears(
      decade,
      decade === null ? null : decadeEnd(decade),
    ),
});

const hasReleaseYearFilter = computed(
  () =>
    selectedReleaseYearMin.value !== null ||
    selectedReleaseYearMax.value !== null,
);

// ── Game length (HowLongToBeat main story) ─────────────────────
// Typed in hours; the API layer converts to the seconds the backend stores.
function lengthBoundInput(value: number | null): string {
  return value === null ? "" : String(value);
}

function parseLengthBound(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function setLengthMin(raw: string) {
  filter.setSelectedFilterLengthHours(
    parseLengthBound(raw),
    selectedLengthMaxHours.value,
  );
}

function setLengthMax(raw: string) {
  filter.setSelectedFilterLengthHours(
    selectedLengthMinHours.value,
    parseLengthBound(raw),
  );
}

const hasLengthFilter = computed(
  () =>
    selectedLengthMinHours.value !== null ||
    selectedLengthMaxHours.value !== null,
);

const hasRatingFilter = computed(
  () => selectedRatingMin.value !== null || selectedRatingMax.value !== null,
);

const hasSizeFilter = computed(
  () =>
    selectedSizeMinBytes.value !== null || selectedSizeMaxBytes.value !== null,
);

// ── Active-filter count (footer badge) ────────────────────────
const activeCount = computed(() => {
  let n = 0;
  for (const f of boolFilters.value) if (f.value.value !== null) n += 1;
  if (selectedPlatforms.value.length > 0) n += 1;
  for (const s of multiSections.value) if (s.selected.value.length > 0) n += 1;
  if (hasReleaseYearFilter.value) n += 1;
  if (hasLengthFilter.value) n += 1;
  if (hasRatingFilter.value) n += 1;
  if (hasSizeFilter.value) n += 1;
  return n;
});

function close() {
  emit("update:modelValue", false);
}

function resetAll() {
  for (const f of boolFilters.value) f.value.value = null;
  filter.setSelectedFilterPlatforms([]);
  filter.setPlatformsLogic("any");
  for (const s of multiSections.value) {
    s.selected.value = [];
    s.setLogic("any");
  }
  filter.setSelectedFilterReleaseYears(null, null);
  filter.setSelectedFilterLengthHours(null, null);
  filter.setSelectedFilterRating(null, null);
  filter.setSelectedFilterSizeBytes(null, null);
}

// Hand off to CreateSmartCollectionDialog: closing the drawer first
// keeps focus management clean (the drawer's escape stack pops before
// the dialog pushes its own).
function saveAsSmartCollection() {
  emit("update:modelValue", false);
  emitter?.emit("showCreateSmartCollectionDialog", null);
}
</script>

<template>
  <RDrawer
    :model-value="modelValue"
    side="right"
    :width="440"
    icon="mdi-filter-variant"
    hide-close
    @update:model-value="(v) => emit('update:modelValue', v)"
  >
    <template #header>
      <span>{{ t("platform.filters") }}</span>
      <RTag v-if="activeCount > 0" tone="brand" size="x-small">
        {{ activeCount }}
      </RTag>
      <div style="flex: 1" />
      <RButton
        size="small"
        variant="outlined"
        color="primary"
        prepend-icon="mdi-playlist-plus"
        :disabled="activeCount === 0"
        @click="saveAsSmartCollection"
      >
        {{ t("collection.save-as-smart") }}
      </RButton>
    </template>

    <!-- ── Boolean tri-state filters ────────────────────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">
        {{ t("platform.properties") }}
      </h3>
      <div class="r-fd__bool-rows">
        <div
          v-for="(cfg, idx) in boolFilters"
          :key="idx"
          class="r-fd__bool-row"
          :class="{ 'r-fd__bool-row--on': cfg.value.value !== null }"
        >
          <span class="r-fd__bool-label">
            <RIcon :icon="cfg.icon" size="16" />
            <span>{{ cfg.label }}</span>
          </span>
          <RSegmentedControl
            :model-value="triFor(cfg.value.value)"
            :items="triItems(cfg)"
            size="small"
            @update:model-value="(v: TriValue) => setTri(cfg, v)"
          />
        </div>
      </div>
    </section>

    <!-- ── Attributes: multi-selects + logic toggle ────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">{{ t("platform.attributes") }}</h3>
      <div class="r-fd__multi-rows">
        <div v-if="showPlatformsFilter" class="r-fd__multi-row">
          <PlatformSelect
            v-model="selectedPlatformIds"
            :items="allPlatforms"
            multiple
            clearable
            hide-details
            promote-filled
            prefix-label="stacked"
            :placeholder="t('common.all-platforms')"
            class="r-fd__multi-select"
          >
            <template #prefix-label>
              <RIcon icon="mdi-monitor" size="14" />
              {{ t("common.platforms") }}
            </template>
          </PlatformSelect>
          <RSegmentedControl
            :model-value="platformsLogic"
            :items="PLATFORM_LOGIC_ITEMS"
            size="small"
            class="r-fd__logic"
            @update:model-value="
              (v: PlatformFilterLogic) => filter.setPlatformsLogic(v)
            "
          />
        </div>
        <div v-for="s in multiSections" :key="s.label" class="r-fd__multi-row">
          <RSelect
            :model-value="s.selected.value"
            :items="
              s.items.value.map((raw) => ({
                title: s.toTitle ? s.toTitle(raw) : raw,
                value: raw,
              }))
            "
            multiple
            searchable
            clearable
            hide-details
            :loading="filterValuesLoading && !s.fixedItems"
            prefix-label="stacked"
            class="r-fd__multi-select"
            @update:model-value="(v) => (s.selected.value = v as string[])"
          >
            <template #prefix-label>
              <RIcon :icon="s.icon" size="14" />
              {{ s.label }}
            </template>
            <template v-if="filterValuesLoading && !s.fixedItems" #no-data>
              {{ t("common.loading") }}
            </template>
          </RSelect>
          <RSegmentedControl
            :model-value="s.logic.value"
            :items="LOGIC_ITEMS"
            size="small"
            class="r-fd__logic"
            @update:model-value="(v: FilterLogicOperator) => s.setLogic(v)"
          />
        </div>
      </div>
    </section>

    <!-- ── Release year ────────────────────────────────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">
        {{ t("platform.release-year") }}
      </h3>
      <RSelect
        v-model="selectedDecade"
        :items="decadeItems"
        clearable
        hide-details
        prefix-label="stacked"
        :placeholder="t('platform.release-year-any')"
      >
        <template #prefix-label>
          <RIcon icon="mdi-calendar-range" size="14" />
          {{ t("platform.release-decade") }}
        </template>
      </RSelect>
      <div class="r-fd__range-row">
        <NumberField
          v-model="selectedReleaseYearMin"
          :label="t('platform.release-year-from')"
          icon="mdi-calendar-outline"
          :parse="parseYear"
          inputmode="numeric"
          :maxlength="4"
          :placeholder="t('platform.release-year-any')"
        />
        <NumberField
          v-model="selectedReleaseYearMax"
          :label="t('platform.release-year-to')"
          icon="mdi-calendar-outline"
          :parse="parseYear"
          inputmode="numeric"
          :maxlength="4"
          :placeholder="t('platform.release-year-any')"
        />
      </div>
      <p v-if="hasReleaseYearFilter" class="r-fd__range-note">
        {{ t("platform.release-year-hides-unknown") }}
      </p>
    </section>

    <!-- ── Game length ─────────────────────────────────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">
        {{ t("platform.game-length") }}
      </h3>
      <div class="r-fd__range-row">
        <RTextField
          :model-value="lengthBoundInput(selectedLengthMinHours)"
          type="number"
          hide-details
          prefix-label="stacked"
          :placeholder="t('platform.length-any')"
          @update:model-value="setLengthMin"
        >
          <template #prefix-label>
            <RIcon icon="mdi-timer-outline" size="14" />
            {{ t("platform.length-from-hours") }}
          </template>
        </RTextField>
        <RTextField
          :model-value="lengthBoundInput(selectedLengthMaxHours)"
          type="number"
          hide-details
          prefix-label="stacked"
          :placeholder="t('platform.length-any')"
          @update:model-value="setLengthMax"
        >
          <template #prefix-label>
            <RIcon icon="mdi-timer-outline" size="14" />
            {{ t("platform.length-to-hours") }}
          </template>
        </RTextField>
      </div>
      <p v-if="hasLengthFilter" class="r-fd__range-note">
        {{ t("platform.length-hides-unknown") }}
      </p>
    </section>

    <!-- ── Rating ──────────────────────────────────────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">
        {{ t("rom.rating") }}
      </h3>
      <div class="r-fd__range-row">
        <NumberField
          v-model="selectedRatingMin"
          :label="t('platform.range-min')"
          icon="mdi-star-outline"
          :max="MAX_RATING"
          placeholder="0"
        />
        <NumberField
          v-model="selectedRatingMax"
          :label="t('platform.range-max')"
          icon="mdi-star-outline"
          :max="MAX_RATING"
          :placeholder="String(MAX_RATING)"
        />
      </div>
      <p v-if="hasRatingFilter" class="r-fd__range-note">
        {{ t("platform.rating-hides-unknown") }}
      </p>
    </section>

    <!-- ── File size ───────────────────────────────────────── -->
    <section class="r-fd__section">
      <h3 class="r-fd__heading">
        {{ t("common.size") }}
      </h3>
      <SizeRangeField
        v-model:min="selectedSizeMinBytes"
        v-model:max="selectedSizeMaxBytes"
      />
      <p v-if="hasSizeFilter" class="r-fd__range-note">
        {{ t("platform.size-hides-unknown") }}
      </p>
    </section>

    <template #footer>
      <RButton
        variant="outlined"
        prepend-icon="mdi-restore"
        :disabled="activeCount === 0"
        @click="resetAll"
      >
        {{ t("platform.reset-filters") }}
      </RButton>
      <div style="flex: 1" />
      <RButton variant="flat" color="primary" @click="close">
        {{ t("common.close") }}
      </RButton>
    </template>
  </RDrawer>
</template>

<style scoped>
.r-fd__section {
  padding: 14px 0;
  border-bottom: 1px solid var(--r-color-border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.r-fd__section:first-of-type {
  padding-top: 0;
}
.r-fd__section:last-of-type {
  border-bottom: 0;
  padding-bottom: 0;
}

.r-fd__heading {
  margin: 0;
  padding: 0 2px;
  font-size: 10px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-muted);
}

/* ── Boolean rows ────────────────────────────────────────────── */
.r-fd__bool-rows {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.r-fd__bool-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  /* The negative margin widens the "on" highlight without moving the content. */
  margin-inline: -8px;
  padding: 8px 12px;
  border-radius: 8px;
  transition: background var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-fd__bool-row--on {
  background: color-mix(in srgb, var(--r-color-brand-primary) 8%, transparent);
}
.r-fd__bool-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--r-color-fg-secondary);
  font-size: 13px;
  font-weight: var(--r-font-weight-medium);
}
.r-fd__bool-row--on .r-fd__bool-label {
  color: var(--r-color-brand-primary);
}

/* ── Multi-select rows ───────────────────────────────────────── */
/* Rows share one column grid so the selects line up even though the
   platforms toggle has one button fewer. */
.r-fd__multi-rows {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  column-gap: 8px;
  row-gap: 14px;
}
.r-fd__multi-row {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: subgrid;
  align-items: end;
}
/* Chrome and Edge below 117 ignore subgrid: size each row on its own. */
@supports not (grid-template-columns: subgrid) {
  .r-fd__multi-row {
    grid-template-columns: minmax(0, 1fr) auto;
    column-gap: 8px;
  }
}
.r-fd__multi-select {
  min-width: 0;
}
/* ── Ranges ──────────────────────────────────────────────────── */
.r-fd__range-row {
  display: grid;
  /* `minmax(0, …)`: a number input's intrinsic width would floor a bare `1fr`. */
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.r-fd__range-note {
  margin: 0;
  padding: 0 2px;
  font-size: 11px;
  line-height: 1.4;
  color: var(--r-color-fg-muted);
}

.r-fd__logic {
  flex-shrink: 0;
  justify-self: end;
  /* Visually align with the select's field box (the stacked label
     sits above, so the row baseline is the field, not the label). */
}
</style>
