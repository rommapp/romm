<script setup lang="ts">
// CollectionSettingsTab: collection-scoped settings rendered as the
// `Settings` tab inside Collection.vue. Same content surface as the
// previous `CollectionSettingsDrawer`, now lives inline in the
// collection view. One component, two branches (drawer-era split):
//
//   * regular → name / description / public, cover artwork
//     (SteamGridDB search · file upload · remove), filter_criteria
//     not applicable.
//   * smart   → name / description / public, editable filter_criteria.
//
// Delete moved into this tab's danger zone (was a kebab menu item in
// the pre-tabs design). The destructive flow is still owned by the
// parent view: `@delete` emit triggers the confirm + router
// navigation in `Collection.vue`.
//
// Cover artwork flow:
//   • Search → emits `showSearchCoverDialog` (global SearchCoverDialog
//     handles it). On selection it emits `updateUrlCover` which we
//     stash as the pending `url_cover` (the preview swaps to the SGDB
//     grid URL).
//   • Upload → native file picker, sets `pendingArtwork` (File),
//     previewed through an object URL.
//   • Remove → marks `removeCover = true`, preview drops to the
//     placeholder mosaic.
//   • Save → PUT /collections/:id with `artwork` and/or `url_cover` and
//     `remove_cover` flag; on success patches the local store.
import { useObjectUrl } from "@vueuse/core";
import type { Emitter } from "mitt";
import { storeToRefs } from "pinia";
import { computed, inject, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import CollectionCoverPicker from "@/components/Collections/CollectionCoverPicker.vue";
import type { Kind as CollectionKind } from "@/components/Collections/CollectionTile.vue";
import DangerZone from "@/components/shared/DangerZone.vue";
import PlatformSelect from "@/components/shared/PlatformSelect.vue";
import VisibilitySwitch from "@/components/shared/VisibilitySwitch.vue";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useSnackbar } from "@/composables/useSnackbar";
import { useWebpSupport } from "@/composables/useWebpSupport";
import { RButton, RIcon, RSegmentedControl, RSelect, RTextField } from "@/lib";
import collectionApi, {
  type UpdatedCollection,
} from "@/services/api/collection";
import storeAuth from "@/stores/auth";
import storeCollections, {
  type Collection,
  type SmartCollection,
} from "@/stores/collections";
import storeGalleryFilter, {
  type FilterLogicOperator,
  type PlatformFilterLogic,
} from "@/stores/galleryFilter";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";
import type { Events } from "@/types/emitter";
import { romStatusMap, type PlayingStatus } from "@/utils";
import { errorMessage } from "@/utils/errorMessage";
import { METADATA_PROVIDER_FILTER_OPTIONS } from "@/utils/metadataProviders";
import {
  buildSmartFilterCriteria,
  type SmartFilterCriteria,
  type GalleryFilterSnapshot,
} from "@/utils/smartCollectionCriteria";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  kind: CollectionKind;
  collection: Collection | SmartCollection;
  deleting?: boolean;
}>();

const emit = defineEmits<{
  (e: "saved", c: Collection | SmartCollection): void;
  (e: "delete"): void;
}>();

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const auth = storeAuth();
const collectionsStore = storeCollections();
const galleryRoms = storeGalleryRoms();
const galleryFilter = storeGalleryFilter();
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
const { toWebp } = useWebpSupport();

// ── Edit form state ─────────────────────────────────────────────
// Mirror v1: name and description are editable. Pending cover
// changes live in `pendingArtwork` (uploaded file) + `pendingUrlCover`
// (SteamGridDB URL) + `removeCover` (flag). Only one of artwork /
// pendingUrlCover applies on save. Visibility saves as soon as it is
// switched, outside the form.
const form = ref({
  name: "",
  description: "",
});
const isPublic = ref(false);
const savingVisibility = ref(false);
const pendingArtwork = ref<File | null>(null);
const pendingUrlCover = ref<string | null>(null);
const artworkUrl = useObjectUrl(pendingArtwork);
const removeCover = ref(false);
const saving = ref(false);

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

function emptyCriteriaForm(): CriteriaForm {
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

function criteriaFormFromCriteria(criteria: SmartFilterCriteria): CriteriaForm {
  const form = emptyCriteriaForm();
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
  ] as CriteriaBooleanKey[]) {
    form[key] = criteria[key] ?? null;
  }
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
  ] as CriteriaListKey[]) {
    form[key] = [...(criteria[key] ?? [])];
  }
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
  ] as const) {
    form[logicKey] = criteria[logicKey] ?? "any";
  }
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

const criteriaForm = ref<CriteriaForm>(emptyCriteriaForm());
const originalCriteria = ref<SmartFilterCriteria>({});

function criteriaFromForm(): SmartFilterCriteria {
  const selectedPlatforms = allPlatforms.value.filter((p) =>
    criteriaForm.value.platform_ids.includes(p.id),
  );
  const snapshot: GalleryFilterSnapshot = {
    searchTerm: criteriaForm.value.search_term || null,
    filterMatched: criteriaForm.value.matched,
    filterFavorites: criteriaForm.value.favorite,
    filterDuplicates: criteriaForm.value.duplicate,
    filterPlayables: criteriaForm.value.playable,
    filterRA: criteriaForm.value.has_ra,
    filterSaves: criteriaForm.value.has_saves,
    filterStates: criteriaForm.value.has_states,
    filterSoundtrack: criteriaForm.value.has_soundtrack,
    filterMissing: criteriaForm.value.missing,
    filterPhysical: criteriaForm.value.physical,
    filterVerified: criteriaForm.value.verified,
    selectedPlatforms,
    platformsLogic: criteriaForm.value.platforms_logic,
    selectedGenres: criteriaForm.value.genres,
    genresLogic: criteriaForm.value.genres_logic,
    selectedFranchises: criteriaForm.value.franchises,
    franchisesLogic: criteriaForm.value.franchises_logic,
    selectedCollections: criteriaForm.value.collections,
    collectionsLogic: criteriaForm.value.collections_logic,
    selectedCompanies: criteriaForm.value.companies,
    companiesLogic: criteriaForm.value.companies_logic,
    selectedPublishers: criteriaForm.value.publishers,
    publishersLogic: criteriaForm.value.publishers_logic,
    selectedDevelopers: criteriaForm.value.developers,
    developersLogic: criteriaForm.value.developers_logic,
    selectedAgeRatings: criteriaForm.value.age_ratings,
    ageRatingsLogic: criteriaForm.value.age_ratings_logic,
    selectedRegions: criteriaForm.value.regions,
    regionsLogic: criteriaForm.value.regions_logic,
    selectedLanguages: criteriaForm.value.languages,
    languagesLogic: criteriaForm.value.languages_logic,
    selectedPlayerCounts: criteriaForm.value.player_counts,
    playerCountsLogic: criteriaForm.value.player_counts_logic,
    selectedMetadataProviders: criteriaForm.value.metadata_providers,
    metadataProvidersLogic: criteriaForm.value.metadata_providers_logic,
    selectedLengthMinHours: criteriaForm.value.hltb_main_story_min,
    selectedLengthMaxHours: criteriaForm.value.hltb_main_story_max,
    selectedTags: criteriaForm.value.tags,
    tagsLogic: criteriaForm.value.tags_logic,
    selectedStatuses: criteriaForm.value.selected_status,
    statusesLogic: criteriaForm.value.statuses_logic,
  };
  const next = buildSmartFilterCriteria(snapshot);
  if (criteriaForm.value.platform_ids.length > 0) {
    next.platform_ids = [...criteriaForm.value.platform_ids];
  }
  return {
    ...(originalCriteria.value.collection_id != null
      ? { collection_id: originalCriteria.value.collection_id }
      : {}),
    ...(originalCriteria.value.virtual_collection_id != null
      ? { virtual_collection_id: originalCriteria.value.virtual_collection_id }
      : {}),
    ...(originalCriteria.value.smart_collection_id != null
      ? { smart_collection_id: originalCriteria.value.smart_collection_id }
      : {}),
    ...next,
  };
}

const criteriaPayload = computed(() => criteriaFromForm());
const criteriaDirty = computed(
  () =>
    JSON.stringify(criteriaPayload.value) !==
    JSON.stringify(originalCriteria.value),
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
        filterGenres.value,
      ],
      [
        "franchises",
        "franchises_logic",
        t("platform.franchise"),
        "mdi-bookshelf",
        filterFranchises.value,
      ],
      [
        "collections",
        "collections_logic",
        t("platform.collection"),
        "mdi-bookmark-outline",
        filterCollections.value,
      ],
      [
        "companies",
        "companies_logic",
        t("platform.company"),
        "mdi-domain",
        filterCompanies.value,
      ],
      [
        "publishers",
        "publishers_logic",
        t("platform.publisher"),
        "mdi-bank-outline",
        filterPublishers.value,
      ],
      [
        "developers",
        "developers_logic",
        t("platform.developer"),
        "mdi-code-tags",
        filterDevelopers.value,
      ],
      [
        "age_ratings",
        "age_ratings_logic",
        t("platform.age-rating"),
        "mdi-account-child",
        filterAgeRatings.value,
      ],
      [
        "regions",
        "regions_logic",
        t("platform.region"),
        "mdi-earth",
        filterRegions.value,
      ],
      [
        "languages",
        "languages_logic",
        t("platform.language"),
        "mdi-translate",
        filterLanguages.value,
      ],
      [
        "tags",
        "tags_logic",
        t("platform.tag"),
        "mdi-tag-outline",
        filterTags.value,
      ],
      [
        "player_counts",
        "player_counts_logic",
        t("platform.player-count"),
        "mdi-account-group",
        filterPlayerCounts.value,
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

function statusTitle(value: string): string {
  return romStatusMap[value as PlayingStatus]?.text ?? value;
}

function setBoolean(key: CriteriaBooleanKey, value: "all" | "yes" | "no") {
  criteriaForm.value[key] = value === "all" ? null : value === "yes";
}

function booleanValue(key: CriteriaBooleanKey): "all" | "yes" | "no" {
  const value = criteriaForm.value[key];
  return value === null ? "all" : value ? "yes" : "no";
}

function setList(key: CriteriaListKey, value: string[]) {
  criteriaForm.value[key] = value;
}

// Ownership / permission gate. Both v1 drawers gate edit / delete on
// `user_id === auth.user.id && scopes.includes("collections.write")`.
// v2 uses the same heuristic since `useCan('collection.edit')` isn't
// yet scoped per-collection.
const isOwner = computed(() => {
  const c = props.collection as { user_id?: number | null };
  return c.user_id != null && c.user_id === auth.user?.id;
});
const canEdit = computed(
  () => isOwner.value && auth.scopes.includes("collections.write"),
);
const canDelete = canEdit;

const dirty = computed(() => {
  const c = props.collection;
  return (
    form.value.name !== c.name ||
    (form.value.description ?? "") !== (c.description ?? "") ||
    (props.kind === "smart" && criteriaDirty.value) ||
    !!pendingArtwork.value ||
    !!pendingUrlCover.value ||
    removeCover.value
  );
});

// Snapshot on mount AND whenever the underlying collection identity
// changes (route swap, socket-driven backend update). Keeps the form
// in sync with the canonical record without trampling in-flight edits
// while a save is running. Accepts an explicit source so `save()` can
// re-sync from the update response: `props.collection` only receives
// the fresh value asynchronously (store swap + parent reassign), so it
// still holds the pre-save object at the moment `save()` snapshots.
function snapshot(source: Collection | SmartCollection = props.collection) {
  const c = source;
  form.value = {
    name: c.name,
    description: c.description ?? "",
  };
  isPublic.value = c.is_public ?? false;
  pendingArtwork.value = null;
  pendingUrlCover.value = null;
  removeCover.value = false;
  if ("filter_criteria" in c) {
    originalCriteria.value = { ...(c.filter_criteria as SmartFilterCriteria) };
    criteriaForm.value = criteriaFormFromCriteria(originalCriteria.value);
  } else {
    originalCriteria.value = {};
    criteriaForm.value = emptyCriteriaForm();
  }
}

watch(
  () => props.collection.id,
  () => {
    if (!saving.value) snapshot();
  },
);

watch(
  [
    () => galleryRoms.metadataLoaded,
    () => galleryRoms.resultEpoch,
    () => props.kind,
  ],
  ([loaded, , kind]) => {
    if (loaded && kind === "smart") void galleryRoms.fetchFilterValues();
  },
  { immediate: true },
);

// External listener: SearchCoverDialog emits `updateUrlCover` with the
// chosen URL. Active only while this tab is mounted.
const onUrlCover = (url: string) => {
  pendingUrlCover.value = url;
  pendingArtwork.value = null;
  removeCover.value = false;
};

onMounted(() => snapshot());
useEmitterEvent("updateUrlCover", onUrlCover);

// ── Cover preview ───────────────────────────────────────────────
const coverSrc = computed<string | null>(() => {
  if (removeCover.value) return null;
  if (artworkUrl.value) return artworkUrl.value;
  if (pendingUrlCover.value) return pendingUrlCover.value;
  const c = props.collection as { path_cover_small?: string | null };
  return c.path_cover_small ? toWebp(c.path_cover_small) : null;
});
const mosaicFallback = computed<string[]>(() => {
  const c = props.collection as { path_covers_small?: string[] };
  return (c.path_covers_small ?? []).slice(0, 4).map(toWebp);
});

// ── Cover actions ───────────────────────────────────────────────
function openSearchCover() {
  emitter?.emit("showSearchCoverDialog", {
    term: props.collection.name,
  });
}

function onFilePicked(file: File) {
  pendingArtwork.value = file;
  pendingUrlCover.value = null;
  removeCover.value = false;
}

function clearArtwork() {
  pendingArtwork.value = null;
  pendingUrlCover.value = null;
  removeCover.value = true;
}

// ── Save ────────────────────────────────────────────────────────
async function save() {
  if (!dirty.value || saving.value || !canEdit.value) return;
  const target = { kind: props.kind, id: props.collection.id };
  saving.value = true;
  try {
    let saved: Collection | SmartCollection;
    if (target.kind === "smart") {
      const payload: SmartCollection = {
        ...(props.collection as SmartCollection),
        name: form.value.name.trim(),
        description: form.value.description,
        is_public: isPublic.value,
        filter_criteria: criteriaPayload.value,
      };
      const { data } = await collectionApi.updateSmartCollection({
        smartCollection: payload,
      });
      saved = data;
    } else {
      const payload: UpdatedCollection = {
        ...(props.collection as Collection),
        name: form.value.name.trim(),
        description: form.value.description,
        is_public: isPublic.value,
        artwork: pendingArtwork.value ?? undefined,
        url_cover: pendingUrlCover.value,
      };
      const { data } = await collectionApi.updateCollection({
        collection: payload,
        removeCover: removeCover.value,
      });
      saved = data;
    }
    snackbar.success(t("collection.updated", "Collection updated"), {
      icon: "mdi-check-bold",
    });
    // Re-sync from the response, not the prop: the prop hasn't been
    // updated yet (see `snapshot` note), so snapshotting it would revert
    // the form to the pre-save values and keep `dirty` true.
    if (syncSaved(saved, target)) snapshot(saved);
  } catch (err) {
    const e = err as {
      response?: { data?: { msg?: string; detail?: string } };
      message?: string;
    };
    snackbar.error(
      `Failed to update collection: ${
        e?.response?.data?.msg ||
        e?.response?.data?.detail ||
        e?.message ||
        "unknown error"
      }`,
      { icon: "mdi-close-circle" },
    );
  } finally {
    saving.value = false;
  }
}

function discard() {
  snapshot();
}

function isShowing(target: { kind: CollectionKind; id: number }): boolean {
  return props.kind === target.kind && props.collection.id === target.id;
}

/** Puts a saved collection in the stores, and hands it to the parent while it
 *  is still the one on screen.
 *
 * Returns:
 *   Whether it still is.
 */
function syncSaved(
  saved: Collection | SmartCollection,
  target: { kind: CollectionKind; id: number },
): boolean {
  if (target.kind === "smart") {
    const data = saved as SmartCollection;
    collectionsStore.updateSmartCollection(data);
    if (galleryRoms.currentSmartCollection?.id === data.id) {
      galleryRoms.setCurrentSmartCollection(data);
    }
  } else {
    const data = saved as Collection;
    collectionsStore.updateCollection(data);
    if (galleryRoms.currentCollection?.id === data.id) {
      galleryRoms.setCurrentCollection(data);
    }
  }
  if (!isShowing(target)) return false;
  emit("saved", saved);
  return true;
}

// Its own route, so an unapplied name or description edit stays a draft.
async function setVisibility(next: boolean) {
  if (!canEdit.value || savingVisibility.value) return;
  const target = { kind: props.kind, id: props.collection.id };
  const previous = isPublic.value;
  isPublic.value = next;
  savingVisibility.value = true;
  try {
    const { data } =
      target.kind === "smart"
        ? await collectionApi.setSmartCollectionVisibility({
            id: target.id,
            isPublic: next,
          })
        : await collectionApi.setCollectionVisibility({
            id: target.id,
            isPublic: next,
          });
    syncSaved(data, target);
  } catch (error) {
    if (isShowing(target)) isPublic.value = previous;
    snackbar.error(
      t("common.cant-update-visibility", { error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    savingVisibility.value = false;
  }
}
</script>

<template>
  <div class="r-settings-column">
    <!-- Cover artwork: regular collections only. Smart collections
         derive their cover from the contained ROMs at runtime, so an
         upload UI here would be misleading. -->
    <CollectionCoverPicker
      v-if="kind === 'regular'"
      :cover-src="coverSrc"
      :mosaic-covers="mosaicFallback"
      :alt="collection.name"
      :disabled="!canEdit"
      @search="openSearchCover"
      @upload="onFilePicked"
      @remove="clearArtwork"
    />

    <!-- Details (edit form): both kinds. -->
    <section class="r-coll-set__section">
      <header class="r-section-head">
        <RIcon icon="mdi-information-outline" size="14" />
        <span>{{ t("common.details", "Details") }}</span>
      </header>
      <div class="r-coll-set__form">
        <RTextField
          v-model="form.name"
          :placeholder="t('collection.name', 'Name')"
          prefix-label="stacked"
          :disabled="!canEdit"
          required
          hide-details
        >
          <template #prefix-label>{{ t("collection.name", "Name") }}</template>
        </RTextField>
        <RTextField
          v-model="form.description"
          :placeholder="t('collection.description', 'Description')"
          prefix-label="stacked"
          :disabled="!canEdit"
          multiline
          :rows="3"
          hide-details
        >
          <template #prefix-label>
            {{ t("collection.description", "Description") }}
          </template>
        </RTextField>
        <div class="r-coll-set__row">
          <VisibilitySwitch
            :model-value="isPublic"
            :disabled="!canEdit || savingVisibility || saving"
            @update:model-value="setVisibility"
          />
        </div>
      </div>
    </section>

    <!-- Smart collection: editable filter criteria. -->
    <section v-if="kind === 'smart'" class="r-coll-set__section">
      <header class="r-section-head">
        <RIcon icon="mdi-filter-variant" size="14" />
        <span>{{ t("collection.filters", "Filters") }}</span>
      </header>
      <div class="r-coll-set__criteria">
        <RTextField
          v-model="criteriaForm.search_term"
          :placeholder="t('common.search')"
          prefix-label="stacked"
          hide-details
        >
          <template #prefix-label>{{ t("common.search") }}</template>
        </RTextField>

        <div class="r-coll-set__bool-grid">
          <div
            v-for="[key, label, icon] in boolFilters"
            :key="key"
            class="r-coll-set__bool-row"
          >
            <span class="r-coll-set__filter-label">
              <RIcon :icon="icon" size="14" />
              <span>{{ label }}</span>
            </span>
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
              @update:model-value="(v) => setBoolean(key, v)"
            />
          </div>
        </div>

        <div class="r-coll-set__multi-row">
          <PlatformSelect
            v-model="criteriaForm.platform_ids"
            :items="allPlatforms"
            multiple
            clearable
            hide-details
            prefix-label="stacked"
            :placeholder="t('common.all-platforms')"
          >
            <template #prefix-label>
              <RIcon icon="mdi-monitor" size="14" />
              {{ t("common.platforms") }}
            </template>
          </PlatformSelect>
          <RSegmentedControl
            :model-value="criteriaForm.platforms_logic"
            :items="logicItems.filter((item) => item.id !== 'all')"
            size="small"
            @update:model-value="(v) => (criteriaForm.platforms_logic = v)"
          />
        </div>

        <div
          v-for="[key, logicKey, label, icon, items] in multiSections"
          :key="key"
          class="r-coll-set__multi-row"
        >
          <RSelect
            :model-value="criteriaForm[key]"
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
            @update:model-value="(v) => setList(key, v as string[])"
          >
            <template #prefix-label>
              <RIcon :icon="icon" size="14" />
              {{ label }}
            </template>
            <template v-if="filterValuesLoading" #no-data>
              {{ t("common.loading") }}
            </template>
          </RSelect>
          <RSegmentedControl
            :model-value="criteriaForm[logicKey]"
            :items="logicItems"
            size="small"
            @update:model-value="(v) => (criteriaForm[logicKey] = v)"
          />
        </div>

        <section class="r-coll-set__length-section">
          <h3 class="r-coll-set__heading">
            {{ t("platform.game-length") }}
          </h3>
          <div class="r-coll-set__length-row">
            <RTextField
              :model-value="criteriaForm.hltb_main_story_min?.toString() ?? ''"
              type="number"
              hide-details
              prefix-label="stacked"
              :placeholder="t('platform.length-any')"
              @update:model-value="
                (v) => (criteriaForm.hltb_main_story_min = v ? Number(v) : null)
              "
            >
              <template #prefix-label>
                <RIcon icon="mdi-timer-outline" size="14" />
                {{ t("platform.length-from-hours") }}
              </template>
            </RTextField>
            <RTextField
              :model-value="criteriaForm.hltb_main_story_max?.toString() ?? ''"
              type="number"
              hide-details
              prefix-label="stacked"
              :placeholder="t('platform.length-any')"
              @update:model-value="
                (v) => (criteriaForm.hltb_main_story_max = v ? Number(v) : null)
              "
            >
              <template #prefix-label>
                <RIcon icon="mdi-timer-outline" size="14" />
                {{ t("platform.length-to-hours") }}
              </template>
            </RTextField>
          </div>
          <p
            v-if="
              criteriaForm.hltb_main_story_min !== null ||
              criteriaForm.hltb_main_story_max !== null
            "
            class="r-coll-set__length-note"
          >
            {{ t("platform.length-hides-unknown") }}
          </p>
        </section>
      </div>
    </section>

    <div v-if="canEdit && dirty" class="r-coll-set__form-actions">
      <RButton variant="text" :disabled="saving" @click="discard">
        {{ t("common.discard", "Discard") }}
      </RButton>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-check"
        :disabled="!form.name.trim() || savingVisibility"
        :loading="saving"
        @click="save"
      >
        {{ t("common.apply", "Apply") }}
      </RButton>
    </div>

    <!-- Delete routes through the parent (confirm dialog + navigation
         lives in Collection.vue). -->
    <DangerZone
      v-if="canDelete"
      :title="t('collection.delete-collection', 'Delete collection')"
      :hint="
        t(
          'collection.delete-collection-hint',
          'Removes the collection from RomM. The ROM files themselves are not deleted.',
        )
      "
    >
      <RButton
        variant="outlined"
        color="danger"
        prepend-icon="mdi-delete-outline"
        :loading="deleting"
        :disabled="deleting"
        @click="emit('delete')"
      >
        {{ t("common.delete", "Delete") }}
      </RButton>
    </DangerZone>
  </div>
</template>

<style scoped>
/* ── Form ───────────────────────────────────────────────────────── */
.r-coll-set__form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.r-coll-set__row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.r-coll-set__form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.r-coll-set__criteria {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.r-coll-set__bool-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 8px;
}
.r-coll-set__bool-row,
.r-coll-set__multi-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
}
.r-coll-set__bool-row {
  justify-content: space-between;
  padding: 8px 0;
  border-bottom: 1px solid var(--r-color-border);
}
.r-coll-set__multi-row {
  align-items: end;
}
.r-coll-set__multi-row > :first-child {
  min-width: 0;
}
.r-coll-set__length-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.r-coll-set__length-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.r-coll-set__heading {
  margin: 0;
  padding: 0 2px;
  font-size: 10px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-muted);
}
.r-coll-set__length-note {
  margin: 0;
  padding: 0 2px;
  color: var(--r-color-fg-muted);
  font-size: 11px;
  line-height: 1.4;
}
.r-coll-set__filter-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
}
html[data-bp~="xs"] .r-coll-set__bool-row,
html[data-bp~="xs"] .r-coll-set__multi-row {
  align-items: stretch;
  grid-template-columns: 1fr;
}
.r-coll-set__filter-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
