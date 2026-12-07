<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import PlatformSelect from "@/components/shared/PlatformSelect.vue";
import { RIcon, RSegmentedControl, RSelect, RTextField } from "@/lib";
import storeGalleryFilter, {
  type FilterLogicOperator,
  type PlatformFilterLogic,
} from "@/stores/galleryFilter";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";
import { romStatusMap, type PlayingStatus } from "@/utils";
import { METADATA_PROVIDER_FILTER_OPTIONS } from "@/utils/metadataProviders";
import {
  buildSmartFilterCriteria,
  type GalleryFilterSnapshot,
  type SmartFilterCriteria,
} from "@/utils/smartCollectionCriteria";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    modelValue: SmartFilterCriteria;
    disabled?: boolean;
  }>(),
  { disabled: false },
);
const emit = defineEmits<{ "update:modelValue": [SmartFilterCriteria] }>();
const { t } = useI18n();
const galleryFilter = storeGalleryFilter();
const galleryRoms = storeGalleryRoms();
const platformsStore = storePlatforms();
const { allPlatforms } = storeToRefs(platformsStore);
const { filterValuesLoading } = storeToRefs(galleryRoms);
const {
  filterGenres,
  filterFranchises,
  filterCollections,
  filterCompanies,
  filterPublishers,
  filterDevelopers,
  filterAgeRatings,
  filterRegions,
  filterLanguages,
  filterPlayerCounts,
  filterTags,
} = storeToRefs(galleryFilter);

type CriteriaBooleanKey =
  | "matched"
  | "favorite"
  | "duplicate"
  | "playable"
  | "has_ra"
  | "has_saves"
  | "has_states"
  | "has_soundtrack"
  | "missing"
  | "physical"
  | "verified";
type CriteriaListKey =
  | "genres"
  | "franchises"
  | "collections"
  | "companies"
  | "publishers"
  | "developers"
  | "age_ratings"
  | "regions"
  | "languages"
  | "player_counts"
  | "metadata_providers"
  | "tags"
  | "selected_status";

interface CriteriaForm {
  search_term: string;
  platform_ids: number[];
  platforms_logic: PlatformFilterLogic;
  matched: boolean | null;
  favorite: boolean | null;
  duplicate: boolean | null;
  playable: boolean | null;
  has_ra: boolean | null;
  has_saves: boolean | null;
  has_states: boolean | null;
  has_soundtrack: boolean | null;
  missing: boolean | null;
  physical: boolean | null;
  verified: boolean | null;
  genres: string[];
  genres_logic: FilterLogicOperator;
  franchises: string[];
  franchises_logic: FilterLogicOperator;
  collections: string[];
  collections_logic: FilterLogicOperator;
  companies: string[];
  companies_logic: FilterLogicOperator;
  publishers: string[];
  publishers_logic: FilterLogicOperator;
  developers: string[];
  developers_logic: FilterLogicOperator;
  age_ratings: string[];
  age_ratings_logic: FilterLogicOperator;
  regions: string[];
  regions_logic: FilterLogicOperator;
  languages: string[];
  languages_logic: FilterLogicOperator;
  player_counts: string[];
  player_counts_logic: FilterLogicOperator;
  metadata_providers: string[];
  metadata_providers_logic: FilterLogicOperator;
  tags: string[];
  tags_logic: FilterLogicOperator;
  selected_status: string[];
  statuses_logic: FilterLogicOperator;
  hltb_main_story_min: number | null;
  hltb_main_story_max: number | null;
}

function emptyForm(): CriteriaForm {
  return {
    search_term: "",
    platform_ids: [],
    platforms_logic: "any",
    matched: null,
    favorite: null,
    duplicate: null,
    playable: null,
    has_ra: null,
    has_saves: null,
    has_states: null,
    has_soundtrack: null,
    missing: null,
    physical: null,
    verified: null,
    genres: [],
    genres_logic: "any",
    franchises: [],
    franchises_logic: "any",
    collections: [],
    collections_logic: "any",
    companies: [],
    companies_logic: "any",
    publishers: [],
    publishers_logic: "any",
    developers: [],
    developers_logic: "any",
    age_ratings: [],
    age_ratings_logic: "any",
    regions: [],
    regions_logic: "any",
    languages: [],
    languages_logic: "any",
    player_counts: [],
    player_counts_logic: "any",
    metadata_providers: [],
    metadata_providers_logic: "any",
    tags: [],
    tags_logic: "any",
    selected_status: [],
    statuses_logic: "any",
    hltb_main_story_min: null,
    hltb_main_story_max: null,
  };
}

function formFromCriteria(criteria: SmartFilterCriteria): CriteriaForm {
  const form = emptyForm();
  for (const key of [
    "matched",
    "favorite",
    "duplicate",
    "playable",
    "has_ra",
    "has_saves",
    "has_states",
    "has_soundtrack",
    "missing",
    "physical",
    "verified",
  ] as CriteriaBooleanKey[])
    form[key] = criteria[key] ?? null;
  for (const key of [
    "genres",
    "franchises",
    "collections",
    "companies",
    "publishers",
    "developers",
    "age_ratings",
    "regions",
    "languages",
    "player_counts",
    "metadata_providers",
    "tags",
    "selected_status",
  ] as CriteriaListKey[])
    form[key] = [...(criteria[key] ?? [])];
  form.search_term = criteria.search_term ?? "";
  form.platform_ids = [...(criteria.platform_ids ?? [])];
  form.platforms_logic = criteria.platforms_logic ?? "any";
  for (const [, logicKey] of [
    ["genres", "genres_logic"],
    ["franchises", "franchises_logic"],
    ["collections", "collections_logic"],
    ["companies", "companies_logic"],
    ["publishers", "publishers_logic"],
    ["developers", "developers_logic"],
    ["age_ratings", "age_ratings_logic"],
    ["regions", "regions_logic"],
    ["languages", "languages_logic"],
    ["player_counts", "player_counts_logic"],
    ["metadata_providers", "metadata_providers_logic"],
    ["tags", "tags_logic"],
    ["selected_status", "statuses_logic"],
  ] as const)
    form[logicKey] = criteria[logicKey] ?? "any";
  form.hltb_main_story_min =
    criteria.hltb_main_story_min == null
      ? null
      : criteria.hltb_main_story_min / 3600;
  form.hltb_main_story_max =
    criteria.hltb_main_story_max == null
      ? null
      : criteria.hltb_main_story_max / 3600;
  return form;
}

const form = ref<CriteriaForm>(formFromCriteria(props.modelValue));
let syncingFromProp = false;
watch(
  () => props.modelValue,
  (value) => {
    syncingFromProp = true;
    form.value = formFromCriteria(value);
  },
  { deep: true },
);

watch(
  [() => galleryRoms.metadataLoaded, () => galleryRoms.resultEpoch],
  ([loaded]) => {
    if (loaded) void galleryRoms.fetchFilterValues();
  },
  { immediate: true },
);

function criteriaFromForm(): SmartFilterCriteria {
  const f = form.value;
  const snapshot: GalleryFilterSnapshot = {
    searchTerm: f.search_term || null,
    filterMatched: f.matched,
    filterFavorites: f.favorite,
    filterDuplicates: f.duplicate,
    filterPlayables: f.playable,
    filterRA: f.has_ra,
    filterSaves: f.has_saves,
    filterStates: f.has_states,
    filterSoundtrack: f.has_soundtrack,
    filterMissing: f.missing,
    filterPhysical: f.physical,
    filterVerified: f.verified,
    selectedPlatforms: allPlatforms.value.filter((p) =>
      f.platform_ids.includes(p.id),
    ),
    platformsLogic: f.platforms_logic,
    selectedGenres: f.genres,
    genresLogic: f.genres_logic,
    selectedFranchises: f.franchises,
    franchisesLogic: f.franchises_logic,
    selectedCollections: f.collections,
    collectionsLogic: f.collections_logic,
    selectedCompanies: f.companies,
    companiesLogic: f.companies_logic,
    selectedPublishers: f.publishers,
    publishersLogic: f.publishers_logic,
    selectedDevelopers: f.developers,
    developersLogic: f.developers_logic,
    selectedAgeRatings: f.age_ratings,
    ageRatingsLogic: f.age_ratings_logic,
    selectedRegions: f.regions,
    regionsLogic: f.regions_logic,
    selectedLanguages: f.languages,
    languagesLogic: f.languages_logic,
    selectedPlayerCounts: f.player_counts,
    playerCountsLogic: f.player_counts_logic,
    selectedMetadataProviders: f.metadata_providers,
    metadataProvidersLogic: f.metadata_providers_logic,
    selectedLengthMinHours: f.hltb_main_story_min,
    selectedLengthMaxHours: f.hltb_main_story_max,
    selectedTags: f.tags,
    tagsLogic: f.tags_logic,
    selectedStatuses: f.selected_status,
    statusesLogic: f.statuses_logic,
  };
  const next = buildSmartFilterCriteria(snapshot, {
    currentPlatform: galleryRoms.currentPlatform,
    currentCollectionId: galleryRoms.currentCollection?.id ?? null,
    currentVirtualCollectionId:
      galleryRoms.currentVirtualCollection?.id ?? null,
    currentSmartCollectionId: galleryRoms.currentSmartCollection?.id ?? null,
  });
  if (f.platform_ids.length) next.platform_ids = [...f.platform_ids];
  return next;
}
watch(
  form,
  () => {
    if (syncingFromProp) {
      syncingFromProp = false;
      return;
    }
    emit("update:modelValue", criteriaFromForm());
  },
  { deep: true },
);

const boolFilters = computed(
  () =>
    [
      ["matched", t("platform.show-matched"), "mdi-link-variant"],
      ["favorite", t("platform.show-favorites"), "mdi-star"],
      ["duplicate", t("platform.show-duplicates"), "mdi-content-copy"],
      ["playable", t("platform.show-playables"), "mdi-play"],
      ["has_ra", t("platform.show-ra"), "mdi-trophy-outline"],
      ["has_saves", t("platform.show-saves"), "mdi-content-save-outline"],
      ["has_states", t("platform.show-states"), "mdi-gamepad-outline"],
      ["has_soundtrack", t("platform.show-soundtrack"), "mdi-music-note"],
      ["missing", t("platform.show-missing"), "mdi-help-circle-outline"],
      ["physical", t("platform.show-physical"), "mdi-disc"],
      ["verified", t("platform.show-verified"), "mdi-check-decagram-outline"],
    ] as const,
);
const logicItems = computed(() => [
  {
    id: "any" as const,
    icon: "mdi-set-all",
    title: t("platform.match-any-logic"),
    ariaLabel: t("platform.match-any-logic"),
  },
  {
    id: "all" as const,
    icon: "mdi-set-center",
    title: t("platform.match-all-logic"),
    ariaLabel: t("platform.match-all-logic"),
  },
  {
    id: "none" as const,
    icon: "mdi-set-none",
    title: t("platform.match-none-logic"),
    ariaLabel: t("platform.match-none-logic"),
  },
]);
const multiSections = computed(
  () =>
    [
      [
        "genres",
        "genres_logic",
        t("platform.genre"),
        "mdi-shape-outline",
        filterGenres?.value ?? [],
      ],
      [
        "franchises",
        "franchises_logic",
        t("platform.franchise"),
        "mdi-bookshelf",
        filterFranchises?.value ?? [],
      ],
      [
        "collections",
        "collections_logic",
        t("platform.collection"),
        "mdi-bookmark-outline",
        filterCollections?.value ?? [],
      ],
      [
        "companies",
        "companies_logic",
        t("platform.company"),
        "mdi-domain",
        filterCompanies?.value ?? [],
      ],
      [
        "publishers",
        "publishers_logic",
        t("platform.publisher"),
        "mdi-bank-outline",
        filterPublishers?.value ?? [],
      ],
      [
        "developers",
        "developers_logic",
        t("platform.developer"),
        "mdi-code-tags",
        filterDevelopers?.value ?? [],
      ],
      [
        "age_ratings",
        "age_ratings_logic",
        t("platform.age-rating"),
        "mdi-account-child",
        filterAgeRatings?.value ?? [],
      ],
      [
        "regions",
        "regions_logic",
        t("platform.region"),
        "mdi-earth",
        filterRegions?.value ?? [],
      ],
      [
        "languages",
        "languages_logic",
        t("platform.language"),
        "mdi-translate",
        filterLanguages?.value ?? [],
      ],
      [
        "tags",
        "tags_logic",
        t("platform.tag"),
        "mdi-tag-outline",
        filterTags?.value ?? [],
      ],
      [
        "player_counts",
        "player_counts_logic",
        t("platform.player-count"),
        "mdi-account-group",
        filterPlayerCounts?.value ?? [],
      ],
      [
        "metadata_providers",
        "metadata_providers_logic",
        t("platform.metadata-provider"),
        "mdi-database-outline",
        METADATA_PROVIDER_FILTER_OPTIONS.map((p) => p.value),
      ],
      [
        "selected_status",
        "statuses_logic",
        t("platform.status"),
        "mdi-flag-outline",
        Object.keys(romStatusMap),
      ],
    ] as const,
);
function statusTitle(value: string) {
  return romStatusMap[value as PlayingStatus]?.text ?? value;
}
function booleanValue(key: CriteriaBooleanKey): "all" | "yes" | "no" {
  const value = form.value[key];
  return value === null ? "all" : value ? "yes" : "no";
}
function setBoolean(key: CriteriaBooleanKey, value: "all" | "yes" | "no") {
  form.value[key] = value === "all" ? null : value === "yes";
}
function setList(key: CriteriaListKey, value: string[]) {
  form.value[key] = value;
}
</script>

<template>
  <div class="r-smart-criteria">
    <RTextField
      v-model="form.search_term"
      :placeholder="t('common.search')"
      prefix-label="stacked"
      hide-details
      :disabled="props.disabled"
    >
      <template #prefix-label>{{ t("common.search") }}</template>
    </RTextField>
    <div class="r-smart-criteria__bool-grid">
      <div
        v-for="[key, label, icon] in boolFilters"
        :key="key"
        class="r-smart-criteria__bool-row"
      >
        <span class="r-smart-criteria__filter-label"
          ><RIcon :icon="icon" size="14" /><span>{{ label }}</span></span
        >
        <RSegmentedControl
          :model-value="booleanValue(key)"
          :items="[
            {
              id: 'all',
              icon: 'mdi-filter-off-outline',
              ariaLabel: t('platform.show-all'),
              title: t('platform.show-all'),
            },
            { id: 'yes', icon, ariaLabel: label, title: label },
            {
              id: 'no',
              icon: 'mdi-close-circle-outline',
              ariaLabel: label,
              title: label,
            },
          ]"
          size="small"
          :disabled="props.disabled"
          @update:model-value="(v) => setBoolean(key, v)"
        />
      </div>
    </div>
    <div class="r-smart-criteria__multi-rows">
      <div class="r-smart-criteria__multi-row">
        <PlatformSelect
          v-model="form.platform_ids"
          :items="allPlatforms"
          multiple
          clearable
          hide-details
          prefix-label="stacked"
          :placeholder="t('common.all-platforms')"
          :disabled="props.disabled"
        >
          <template #prefix-label
            ><RIcon icon="mdi-monitor" size="14" />
            {{ t("common.platforms") }}</template
          >
        </PlatformSelect>
        <RSegmentedControl
          :model-value="form.platforms_logic"
          :items="logicItems.filter((item) => item.id !== 'all')"
          size="small"
          :disabled="props.disabled"
          @update:model-value="(v) => (form.platforms_logic = v)"
        />
      </div>
      <div
        v-for="[key, logicKey, label, icon, items] in multiSections"
        :key="key"
        class="r-smart-criteria__multi-row"
      >
        <RSelect
          :model-value="form[key]"
          :items="
            items.map((value) => ({
              title: key === 'selected_status' ? statusTitle(value) : value,
              value,
            }))
          "
          multiple
          searchable
          clearable
          hide-details
          :loading="filterValuesLoading"
          prefix-label="stacked"
          :disabled="props.disabled"
          @update:model-value="(v) => setList(key, v as string[])"
        >
          <template #prefix-label
            ><RIcon :icon="icon" size="14" /> {{ label }}</template
          >
          <template v-if="filterValuesLoading" #no-data>
            {{ t("common.loading") }}
          </template>
        </RSelect>
        <RSegmentedControl
          :model-value="form[logicKey]"
          :items="logicItems"
          size="small"
          :disabled="props.disabled"
          @update:model-value="(v) => (form[logicKey] = v)"
        />
      </div>
    </div>
    <section class="r-smart-criteria__length-section">
      <h3 class="r-smart-criteria__heading">
        {{ t("platform.game-length") }}
      </h3>
      <div class="r-smart-criteria__length-row">
        <RTextField
          :model-value="form.hltb_main_story_min?.toString() ?? ''"
          type="number"
          hide-details
          prefix-label="stacked"
          :placeholder="t('platform.length-any')"
          :disabled="props.disabled"
          @update:model-value="
            (v) => (form.hltb_main_story_min = v ? Number(v) : null)
          "
        >
          <template #prefix-label
            ><RIcon icon="mdi-timer-outline" size="14" />
            {{ t("platform.length-from-hours") }}</template
          >
        </RTextField>
        <RTextField
          :model-value="form.hltb_main_story_max?.toString() ?? ''"
          type="number"
          hide-details
          prefix-label="stacked"
          :placeholder="t('platform.length-any')"
          :disabled="props.disabled"
          @update:model-value="
            (v) => (form.hltb_main_story_max = v ? Number(v) : null)
          "
        >
          <template #prefix-label
            ><RIcon icon="mdi-timer-outline" size="14" />
            {{ t("platform.length-to-hours") }}</template
          >
        </RTextField>
      </div>
      <p
        v-if="
          form.hltb_main_story_min !== null || form.hltb_main_story_max !== null
        "
        class="r-smart-criteria__length-note"
      >
        {{ t("platform.length-hides-unknown") }}
      </p>
    </section>
  </div>
</template>

<style scoped>
.r-smart-criteria {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.r-smart-criteria__bool-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.r-smart-criteria__bool-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.r-smart-criteria__filter-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
}
.r-smart-criteria__multi-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  column-gap: 8px;
}
.r-smart-criteria__multi-rows {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.r-smart-criteria__length-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.r-smart-criteria__length-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.r-smart-criteria__heading {
  margin: 0;
  padding: 0 2px;
  font-size: 10px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-muted);
}
.r-smart-criteria__length-note {
  margin: 0;
  padding: 0 2px;
  color: var(--r-color-fg-muted);
  font-size: 11px;
  line-height: 1.4;
}
</style>
