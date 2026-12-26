// useGalleryFilterUrl: bookmarkable gallery filters via URL query
// params. Round-trips between Vue Router's `route.query` and the
// canonical `galleryFilter` Pinia store.
//
// Why: per constitution §VI.D, "active filters / search query / sort"
// are bookmarkable session state: they belong in the URL so anyone
// copying a link reproduces what they see.
//
// URL schema is intentionally identical to v1's `FilterDrawer/Base.vue`
// so links survive a v1↔v2 round-trip:
//
//   ?search=…
//   ?matched=true|false               (filterMatched)
//   ?filterFavorites=true|false       (filterFavorites)
//   ?filterDuplicates=true|false
//   ?filterPlayables=true|false
//   ?filterMissing=true|false
//   ?filterPhysical=true|false
//   ?filterOwnedOnSteam=true|false
//   ?filterVerified=true|false
//   ?filterRA=true|false
//   ?filterSaves=true|false
//   ?filterStates=true|false
//   ?filterSoundtrack=true|false
//   ?platforms=1,2,3&platformsLogic=any|none  (selectedPlatforms IDs)
//   ?genres=a,b&genresLogic=any|all|none
//   ?franchises=…&franchisesLogic=…
//   ?collections=…&collectionsLogic=…
//   ?companies=…&companiesLogic=…
//   ?publishers=…&publishersLogic=…
//   ?developers=…&developersLogic=…
//   ?ageRatings=…&ageRatingsLogic=…
//   ?regions=…&regionsLogic=…
//   ?languages=…&languagesLogic=…
//   ?statuses=…&statusesLogic=…
//   ?playerCounts=…&playerCountsLogic=…
//   ?metadataProviders=…&metadataProvidersLogic=…
//   ?tags=…&tagsLogic=…
//   ?releaseTypes=…&releaseTypesLogic=…
//   ?lengthMin=…&lengthMax=…   (HowLongToBeat main story, in hours)
//   ?yearMin=…&yearMax=…   (release year)
//   ?ratingMin=…&ratingMax=…   (average rating, 0 to 100)
//   ?sizeMin=…&sizeMax=…   (total file size, in bytes)
//
// Direction notes:
//   * URL → store fires on every `route.query` change (browser back /
//     forward / pasted URLs / programmatic route changes).
//   * Store → URL pushes via `patchQuery` (no history per keystroke).
//     Writes are debounced so a flood of toggles produces one URL update.
//   * On mount we apply the URL value once so the gallery's setup reads
//     the correct store state before its first render.
//   * Platforms are looked up by ID against `platformsStore`. If the
//     store isn't populated yet, the lookup retries when platforms load.
import { useDebounceFn } from "@vueuse/core";
import { storeToRefs } from "pinia";
import { onMounted, onScopeDispose, watch } from "vue";
import { type LocationQueryValue, useRoute, useRouter } from "vue-router";
import storeGalleryFilter, {
  MAX_RATING,
  type FilterLogicOperator,
  type PlatformFilterLogic,
} from "@/stores/galleryFilter";
import storePlatforms from "@/stores/platforms";
import { parseYear } from "@/utils/releaseYears";
import { syncQueryParam } from "@/utils/routeQuery";

// Pure helpers: no Vue context. Easier to reason about and test if we
// ever want to.

// `route.query[key]` is undefined when the param is absent.
type QueryValue = LocationQueryValue | LocationQueryValue[] | undefined;

function qStr(v: QueryValue): string | null {
  if (Array.isArray(v)) return v[0] ?? null;
  return typeof v === "string" && v.length > 0 ? v : null;
}

function qBool(v: QueryValue): boolean | null {
  const s = qStr(v);
  if (s === "true") return true;
  if (s === "false") return false;
  return null;
}

function qList(v: QueryValue): string[] {
  const s = qStr(v);
  if (!s) return [];
  return s.split(",").filter((p) => p.trim());
}

// Values without an operator mean "any", so a link naming only values gets
// the default match; with no values the store's pending operator stays put.
function qLogic(v: QueryValue, values: QueryValue): FilterLogicOperator | null {
  const s = qStr(v);
  if (s === "any" || s === "all" || s === "none") return s;
  return qList(values).length > 0 ? "any" : null;
}

function qPlatformLogic(v: QueryValue): PlatformFilterLogic | null {
  const s = qStr(v);
  if (s === "any" || s === "none") return s;
  return null;
}

function qHours(v: QueryValue): number | null {
  const s = qStr(v);
  if (s === null) return null;
  const n = Number(s);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

function qYear(v: QueryValue): number | null {
  return parseYear(qStr(v) ?? "");
}

function qRating(v: QueryValue): number | null {
  const n = Number(qStr(v) ?? Number.NaN);
  return n >= 0 && n <= MAX_RATING ? n : null;
}

function qBytes(v: QueryValue): number | null {
  const n = Number(qStr(v) ?? Number.NaN);
  return Number.isSafeInteger(n) && n >= 0 ? n : null;
}

function eqStrArr(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
}

export function useGalleryFilterUrl() {
  const route = useRoute();
  const router = useRouter();
  const filter = storeGalleryFilter();
  const platformsStore = storePlatforms();
  const platformsRefs = storeToRefs(platformsStore);
  const {
    searchTerm,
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
    selectedGenres,
    selectedFranchises,
    selectedCollections,
    selectedCompanies,
    selectedPublishers,
    selectedDevelopers,
    selectedAgeRatings,
    selectedRegions,
    selectedLanguages,
    selectedPlayerCounts,
    selectedMetadataProviders,
    selectedTags,
    selectedReleaseTypes,
    selectedStatuses,
    selectedLengthMinHours,
    selectedLengthMaxHours,
    selectedReleaseYearMin,
    selectedReleaseYearMax,
    selectedRatingMin,
    selectedRatingMax,
    selectedSizeMinBytes,
    selectedSizeMaxBytes,
    genresLogic,
    franchisesLogic,
    collectionsLogic,
    companiesLogic,
    publishersLogic,
    developersLogic,
    ageRatingsLogic,
    regionsLogic,
    languagesLogic,
    playerCountsLogic,
    metadataProvidersLogic,
    tagsLogic,
    releaseTypesLogic,
    statusesLogic,
  } = storeToRefs(filter);

  // ── URL → store ──────────────────────────────────────────────
  // Hydrates the store with whatever the URL currently holds.
  // Comparisons skip writes when nothing changed, which keeps the
  // store→URL watcher below from echoing.
  function applyFromUrl() {
    const q = route.query;

    const url = {
      search: qStr(q.search),
      matched: qBool(q.matched),
      filterFavorites: qBool(q.filterFavorites),
      filterDuplicates: qBool(q.filterDuplicates),
      filterPlayables: qBool(q.filterPlayables),
      filterMissing: qBool(q.filterMissing),
      filterPhysical: qBool(q.filterPhysical),
      filterOwnedOnSteam: qBool(q.filterOwnedOnSteam),
      filterVerified: qBool(q.filterVerified),
      filterRA: qBool(q.filterRA),
      filterSaves: qBool(q.filterSaves),
      filterStates: qBool(q.filterStates),
      filterSoundtrack: qBool(q.filterSoundtrack),
      platformIds: qList(q.platforms)
        .map((s) => Number(s))
        .filter((n) => !Number.isNaN(n)),
      platformsLogic: qPlatformLogic(q.platformsLogic),
      genres: qList(q.genres),
      genresLogic: qLogic(q.genresLogic, q.genres),
      franchises: qList(q.franchises),
      franchisesLogic: qLogic(q.franchisesLogic, q.franchises),
      collections: qList(q.collections),
      collectionsLogic: qLogic(q.collectionsLogic, q.collections),
      companies: qList(q.companies),
      companiesLogic: qLogic(q.companiesLogic, q.companies),
      publishers: qList(q.publishers),
      publishersLogic: qLogic(q.publishersLogic, q.publishers),
      developers: qList(q.developers),
      developersLogic: qLogic(q.developersLogic, q.developers),
      ageRatings: qList(q.ageRatings),
      ageRatingsLogic: qLogic(q.ageRatingsLogic, q.ageRatings),
      regions: qList(q.regions),
      regionsLogic: qLogic(q.regionsLogic, q.regions),
      languages: qList(q.languages),
      languagesLogic: qLogic(q.languagesLogic, q.languages),
      playerCounts: qList(q.playerCounts),
      playerCountsLogic: qLogic(q.playerCountsLogic, q.playerCounts),
      metadataProviders: qList(q.metadataProviders),
      metadataProvidersLogic: qLogic(
        q.metadataProvidersLogic,
        q.metadataProviders,
      ),
      tags: qList(q.tags),
      tagsLogic: qLogic(q.tagsLogic, q.tags),
      releaseTypes: qList(q.releaseTypes),
      releaseTypesLogic: qLogic(q.releaseTypesLogic, q.releaseTypes),
      statuses: qList(q.statuses),
      statusesLogic: qLogic(q.statusesLogic, q.statuses),
      lengthMin: qHours(q.lengthMin),
      lengthMax: qHours(q.lengthMax),
      yearMin: qYear(q.yearMin),
      yearMax: qYear(q.yearMax),
      ratingMin: qRating(q.ratingMin),
      ratingMax: qRating(q.ratingMax),
      sizeMin: qBytes(q.sizeMin),
      sizeMax: qBytes(q.sizeMax),
    };

    if (url.search !== searchTerm.value) searchTerm.value = url.search;

    if (url.matched !== filterMatched.value) filterMatched.value = url.matched;
    if (url.filterFavorites !== filterFavorites.value)
      filterFavorites.value = url.filterFavorites;
    if (url.filterDuplicates !== filterDuplicates.value)
      filterDuplicates.value = url.filterDuplicates;
    if (url.filterPlayables !== filterPlayables.value)
      filterPlayables.value = url.filterPlayables;
    if (url.filterMissing !== filterMissing.value)
      filterMissing.value = url.filterMissing;
    if (url.filterPhysical !== filterPhysical.value)
      filterPhysical.value = url.filterPhysical;
    if (url.filterOwnedOnSteam !== filterOwnedOnSteam.value)
      filterOwnedOnSteam.value = url.filterOwnedOnSteam;
    if (url.filterVerified !== filterVerified.value)
      filterVerified.value = url.filterVerified;
    if (url.filterRA !== filterRA.value) filterRA.value = url.filterRA;
    if (url.filterSaves !== filterSaves.value)
      filterSaves.value = url.filterSaves;
    if (url.filterStates !== filterStates.value)
      filterStates.value = url.filterStates;
    if (url.filterSoundtrack !== filterSoundtrack.value)
      filterSoundtrack.value = url.filterSoundtrack;

    // Platforms: lookup objects from IDs. If the platform store hasn't
    // hydrated yet, the watch below retries when it does.
    if (url.platformIds.length > 0) {
      const looked = url.platformIds
        .map((id) => platformsRefs.allPlatforms.value.find((p) => p.id === id))
        .filter((p): p is NonNullable<typeof p> => Boolean(p));
      const currentIds = selectedPlatforms.value.map((p) => p.id);
      if (!eqStrArr(currentIds.map(String), url.platformIds.map(String))) {
        // Only push the lookup result if we got every platform: partial
        // matches would silently drop filters the user expects to see.
        if (looked.length === url.platformIds.length) {
          filter.setSelectedFilterPlatforms(looked);
        }
      }
    } else if (selectedPlatforms.value.length > 0) {
      filter.setSelectedFilterPlatforms([]);
    }
    // A link with platforms and no logic includes them. Without platforms the
    // logic is never written, so a toggle picked ahead of a platform survives.
    const nextPlatformsLogic =
      url.platformsLogic ?? (url.platformIds.length > 0 ? "any" : null);
    if (nextPlatformsLogic && nextPlatformsLogic !== platformsLogic.value)
      filter.setPlatformsLogic(nextPlatformsLogic);

    // Multi-select string arrays.
    if (!eqStrArr(url.genres, selectedGenres.value))
      filter.setSelectedFilterGenres(url.genres);
    if (url.genresLogic && url.genresLogic !== genresLogic.value)
      filter.setGenresLogic(url.genresLogic);

    if (!eqStrArr(url.franchises, selectedFranchises.value))
      filter.setSelectedFilterFranchises(url.franchises);
    if (url.franchisesLogic && url.franchisesLogic !== franchisesLogic.value)
      filter.setFranchisesLogic(url.franchisesLogic);

    if (!eqStrArr(url.collections, selectedCollections.value))
      filter.setSelectedFilterCollections(url.collections);
    if (url.collectionsLogic && url.collectionsLogic !== collectionsLogic.value)
      filter.setCollectionsLogic(url.collectionsLogic);

    if (!eqStrArr(url.companies, selectedCompanies.value))
      filter.setSelectedFilterCompanies(url.companies);
    if (url.companiesLogic && url.companiesLogic !== companiesLogic.value)
      filter.setCompaniesLogic(url.companiesLogic);

    if (!eqStrArr(url.publishers, selectedPublishers.value))
      filter.setSelectedFilterPublishers(url.publishers);
    if (url.publishersLogic && url.publishersLogic !== publishersLogic.value)
      filter.setPublishersLogic(url.publishersLogic);

    if (!eqStrArr(url.developers, selectedDevelopers.value))
      filter.setSelectedFilterDevelopers(url.developers);
    if (url.developersLogic && url.developersLogic !== developersLogic.value)
      filter.setDevelopersLogic(url.developersLogic);

    if (!eqStrArr(url.ageRatings, selectedAgeRatings.value))
      filter.setSelectedFilterAgeRatings(url.ageRatings);
    if (url.ageRatingsLogic && url.ageRatingsLogic !== ageRatingsLogic.value)
      filter.setAgeRatingsLogic(url.ageRatingsLogic);

    if (!eqStrArr(url.regions, selectedRegions.value))
      filter.setSelectedFilterRegions(url.regions);
    if (url.regionsLogic && url.regionsLogic !== regionsLogic.value)
      filter.setRegionsLogic(url.regionsLogic);

    if (!eqStrArr(url.languages, selectedLanguages.value))
      filter.setSelectedFilterLanguages(url.languages);
    if (url.languagesLogic && url.languagesLogic !== languagesLogic.value)
      filter.setLanguagesLogic(url.languagesLogic);

    if (!eqStrArr(url.playerCounts, selectedPlayerCounts.value))
      filter.setSelectedFilterPlayerCounts(url.playerCounts);
    if (
      url.playerCountsLogic &&
      url.playerCountsLogic !== playerCountsLogic.value
    )
      filter.setPlayerCountsLogic(url.playerCountsLogic);

    if (!eqStrArr(url.metadataProviders, selectedMetadataProviders.value))
      filter.setSelectedFilterMetadataProviders(url.metadataProviders);
    if (
      url.metadataProvidersLogic &&
      url.metadataProvidersLogic !== metadataProvidersLogic.value
    )
      filter.setMetadataProvidersLogic(url.metadataProvidersLogic);

    if (!eqStrArr(url.tags, selectedTags.value))
      filter.setSelectedFilterTags(url.tags);
    if (url.tagsLogic && url.tagsLogic !== tagsLogic.value)
      filter.setTagsLogic(url.tagsLogic);

    if (!eqStrArr(url.releaseTypes, selectedReleaseTypes.value))
      filter.setSelectedFilterReleaseTypes(url.releaseTypes);
    if (
      url.releaseTypesLogic &&
      url.releaseTypesLogic !== releaseTypesLogic.value
    )
      filter.setReleaseTypesLogic(url.releaseTypesLogic);

    if (!eqStrArr(url.statuses, selectedStatuses.value))
      filter.setSelectedFilterStatuses(url.statuses);
    if (url.statusesLogic && url.statusesLogic !== statusesLogic.value)
      filter.setStatusesLogic(url.statusesLogic);

    if (
      url.lengthMin !== selectedLengthMinHours.value ||
      url.lengthMax !== selectedLengthMaxHours.value
    ) {
      filter.setSelectedFilterLengthHours(url.lengthMin, url.lengthMax);
    }

    if (
      url.yearMin !== selectedReleaseYearMin.value ||
      url.yearMax !== selectedReleaseYearMax.value
    ) {
      filter.setSelectedFilterReleaseYears(url.yearMin, url.yearMax);
    }

    if (
      url.ratingMin !== selectedRatingMin.value ||
      url.ratingMax !== selectedRatingMax.value
    ) {
      filter.setSelectedFilterRating(url.ratingMin, url.ratingMax);
    }

    if (
      url.sizeMin !== selectedSizeMinBytes.value ||
      url.sizeMax !== selectedSizeMaxBytes.value
    ) {
      filter.setSelectedFilterSizeBytes(url.sizeMin, url.sizeMax);
    }
  }

  // Apply once before the view's setup reads any of the refs.
  applyFromUrl();
  onMounted(applyFromUrl);

  // URL → store. Covers back/forward / addressbar paste / programmatic
  // route changes. Comparing against the current store value inside
  // `applyFromUrl` is what stops the loop with the store→URL watcher.
  watch(
    () => route.query,
    () => applyFromUrl(),
    { deep: true },
  );

  // Platforms can hydrate after the composable runs (gallery fetches
  // platforms in the background). Re-apply when the store gains items
  // so `?platforms=…` from a bookmark lands correctly.
  watch(
    () => platformsRefs.allPlatforms.value.length,
    () => applyFromUrl(),
  );

  // ── Store → URL ──────────────────────────────────────────────
  // Debounced so a flurry of changes (closing a chip wipes the whole
  // list one at a time) collapses into a single URL write.
  function pushToUrl() {
    const patch: Record<string, string | undefined> = {};

    function setOrDelete(key: string, value: string | null) {
      patch[key] = value === null || value === "" ? undefined : value;
    }
    function setBool(key: string, v: boolean | null) {
      setOrDelete(key, v === null ? null : String(v));
    }
    function setList(key: string, v: string[]) {
      setOrDelete(key, v.length > 0 ? v.join(",") : null);
    }

    setOrDelete("search", searchTerm.value);
    setBool("matched", filterMatched.value);
    setBool("filterFavorites", filterFavorites.value);
    setBool("filterDuplicates", filterDuplicates.value);
    setBool("filterPlayables", filterPlayables.value);
    setBool("filterMissing", filterMissing.value);
    setBool("filterPhysical", filterPhysical.value);
    setBool("filterOwnedOnSteam", filterOwnedOnSteam.value);
    setBool("filterVerified", filterVerified.value);
    setBool("filterRA", filterRA.value);
    setBool("filterSaves", filterSaves.value);
    setBool("filterStates", filterStates.value);
    setBool("filterSoundtrack", filterSoundtrack.value);

    setList(
      "platforms",
      selectedPlatforms.value.map((p) => String(p.id)),
    );
    setOrDelete(
      "platformsLogic",
      selectedPlatforms.value.length > 0 ? platformsLogic.value : null,
    );

    setList("genres", selectedGenres.value);
    setOrDelete(
      "genresLogic",
      selectedGenres.value.length > 0 ? genresLogic.value : null,
    );
    setList("franchises", selectedFranchises.value);
    setOrDelete(
      "franchisesLogic",
      selectedFranchises.value.length > 0 ? franchisesLogic.value : null,
    );
    setList("collections", selectedCollections.value);
    setOrDelete(
      "collectionsLogic",
      selectedCollections.value.length > 0 ? collectionsLogic.value : null,
    );
    setList("companies", selectedCompanies.value);
    setOrDelete(
      "companiesLogic",
      selectedCompanies.value.length > 0 ? companiesLogic.value : null,
    );
    setList("publishers", selectedPublishers.value);
    setOrDelete(
      "publishersLogic",
      selectedPublishers.value.length > 0 ? publishersLogic.value : null,
    );
    setList("developers", selectedDevelopers.value);
    setOrDelete(
      "developersLogic",
      selectedDevelopers.value.length > 0 ? developersLogic.value : null,
    );
    setList("ageRatings", selectedAgeRatings.value);
    setOrDelete(
      "ageRatingsLogic",
      selectedAgeRatings.value.length > 0 ? ageRatingsLogic.value : null,
    );
    setList("regions", selectedRegions.value);
    setOrDelete(
      "regionsLogic",
      selectedRegions.value.length > 0 ? regionsLogic.value : null,
    );
    setList("languages", selectedLanguages.value);
    setOrDelete(
      "languagesLogic",
      selectedLanguages.value.length > 0 ? languagesLogic.value : null,
    );
    setList("playerCounts", selectedPlayerCounts.value);
    setOrDelete(
      "playerCountsLogic",
      selectedPlayerCounts.value.length > 0 ? playerCountsLogic.value : null,
    );
    setList("metadataProviders", selectedMetadataProviders.value);
    setOrDelete(
      "metadataProvidersLogic",
      selectedMetadataProviders.value.length > 0
        ? metadataProvidersLogic.value
        : null,
    );
    setList("tags", selectedTags.value);
    setOrDelete(
      "tagsLogic",
      selectedTags.value.length > 0 ? tagsLogic.value : null,
    );
    setList("releaseTypes", selectedReleaseTypes.value);
    setOrDelete(
      "releaseTypesLogic",
      selectedReleaseTypes.value.length > 0 ? releaseTypesLogic.value : null,
    );
    setList("statuses", selectedStatuses.value);
    setOrDelete(
      "statusesLogic",
      selectedStatuses.value.length > 0 ? statusesLogic.value : null,
    );
    setOrDelete(
      "lengthMin",
      selectedLengthMinHours.value === null
        ? null
        : String(selectedLengthMinHours.value),
    );
    setOrDelete(
      "lengthMax",
      selectedLengthMaxHours.value === null
        ? null
        : String(selectedLengthMaxHours.value),
    );
    setOrDelete(
      "yearMin",
      selectedReleaseYearMin.value === null
        ? null
        : String(selectedReleaseYearMin.value),
    );
    setOrDelete(
      "yearMax",
      selectedReleaseYearMax.value === null
        ? null
        : String(selectedReleaseYearMax.value),
    );
    for (const [key, bound] of [
      ["ratingMin", selectedRatingMin],
      ["ratingMax", selectedRatingMax],
      ["sizeMin", selectedSizeMinBytes],
      ["sizeMax", selectedSizeMaxBytes],
    ] as const) {
      setOrDelete(key, bound.value === null ? null : String(bound.value));
    }

    // Only changed keys are written, so a write held back by a same-page
    // navigation can't restore values that navigation replaced.
    for (const [key, value] of Object.entries(patch)) {
      syncQueryParam(router, key, value);
    }
  }
  const pushDebounced = useDebounceFn(pushToUrl, 250);
  // Once the gallery is gone its store state no longer describes the URL.
  onScopeDispose(() => pushDebounced.cancel());

  // Watch every store field that maps to a URL key. A single deep
  // watcher on the store would be cheaper but pulls in changes to
  // non-URL fields (drawer open state, filter ITEMS lists) that we
  // don't want to react to.
  watch(
    [
      searchTerm,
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
      selectedGenres,
      genresLogic,
      selectedFranchises,
      franchisesLogic,
      selectedCollections,
      collectionsLogic,
      selectedCompanies,
      companiesLogic,
      selectedPublishers,
      publishersLogic,
      selectedDevelopers,
      developersLogic,
      selectedAgeRatings,
      ageRatingsLogic,
      selectedRegions,
      regionsLogic,
      selectedLanguages,
      languagesLogic,
      selectedPlayerCounts,
      playerCountsLogic,
      selectedMetadataProviders,
      metadataProvidersLogic,
      selectedTags,
      tagsLogic,
      selectedReleaseTypes,
      releaseTypesLogic,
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
    ],
    () => pushDebounced(),
    { deep: true },
  );
}
