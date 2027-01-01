// galleryRoms: windowed/sparse store for the active gallery list.
//
// What lives here:
//   - the gallery context (currentPlatform / Collection / Virtual / Smart),
//   - the total ROM count + per-letter offset table from the backend,
//   - a sparse `byPosition` map that holds whatever windows have been
//     fetched so far,
//   - book-keeping for in-flight / loaded / failed windows.
//
// Visible rows drive random-access window loads, including rows whose
// positions have not been fetched yet.
//
// What does NOT live here:
//   - detailedRoms, recentRoms and continuePlayingRoms (`stores/roms`),
//   - selection state (`stores/gallerySelection`).
import axios from "axios";
import { defineStore } from "pinia";
import { nextTick } from "vue";
import type { RomFiltersDict, SimpleRomSchema } from "@/__generated__/";
import type { CustomLimitOffsetPage_SimpleRomSchema_ as GetRomsResponse } from "@/__generated__/models/CustomLimitOffsetPage_SimpleRomSchema_";
import { useUISettings } from "@/app/composables/useUISettings";
import romApi, {
  type FilterValuesParams,
  type GetRomsParams,
} from "@/app/services/api/rom";
import {
  type Collection,
  type SmartCollection,
  type VirtualCollection,
} from "@/app/stores/collections";
import storeGalleryFilter, {
  type PlatformFilterLogic,
} from "@/app/stores/galleryFilter";
import storePlatforms, { type Platform } from "@/app/stores/platforms";
import type { ExtractPiniaStoreType } from "@/app/types";
import { playtimeHoursToSeconds } from "@/app/utils/time";

export type SimpleRom = SimpleRomSchema;

/** Sort keys the backend accepts for `/roms` ordering. The handler
 * resolves the column against `Rom`, then `RomMetadata`, then
 * `RomUser`, so this includes fields that aren't direct properties of
 * `SimpleRomSchema` (e.g. `first_release_date` lives on RomMetadata).
 * Keep this in sync with the columns the gallery surface exposes. */
const GALLERY_ORDER_KEYS = [
  "name",
  "fs_name",
  "platform_id",
  "fs_size_bytes",
  "created_at",
  "updated_at",
  "first_release_date",
  "average_rating",
  "hltb_main_story",
  "last_played",
  "play_time_ms",
] as const;

export type GalleryOrderKey = (typeof GALLERY_ORDER_KEYS)[number];

export type GalleryOrderDir = "asc" | "desc";

export const DEFAULT_ORDER_BY: GalleryOrderKey = "name";
export const DEFAULT_ORDER_DIR: GalleryOrderDir = "asc";

/** Narrows an untrusted string (a URL query param) to a sort key. */
export function isGalleryOrderKey(value: string): value is GalleryOrderKey {
  return (GALLERY_ORDER_KEYS as readonly string[]).includes(value);
}

/** The keys whose `char_index` holds first letters, listed here because an
 * unfetched gallery leaves `charIndex` empty. Other keys group into sections. */
const LEXICAL_ORDER_KEYS: ReadonlySet<string> = new Set(["name", "fs_name"]);

/** The `char_index` key the backend files roms without a sort value under. */
export const UNKNOWN_SECTION = "Unknown";

export function orderSupportsLetters(key: GalleryOrderKey): boolean {
  return LEXICAL_ORDER_KEYS.has(key);
}

export function isGalleryOrderDir(value: string): value is GalleryOrderDir {
  return value === "asc" || value === "desc";
}

type GalleryFilterStore = ExtractPiniaStoreType<typeof storeGalleryFilter>;

// Default window size: the backend's pagination limit. Smaller windows
// mean more round-trips but finer-grained fills; larger windows mean
// fewer requests but each one downloads more.
const WINDOW_SIZE = 72;

// Page size for the whole-result fetch behind "select all": the
// backend's ceiling on the `/roms` limit param (le=1_000). Exported
// for the tests that exercise the paging.
export const SELECT_ALL_PAGE_SIZE = 1_000;

// One home for "skip every sidecar": each flag is its own server-side
// scan, and a misspelled name would silently re-enable one.
export const NO_SIDECARS: SidecarOptions = {
  withCharIndex: false,
  withRomIdIndex: false,
};

// Sidecars plus the COUNT, for fetches that only need their items.
const SKIP_AGGREGATES = { ...NO_SIDECARS, withTotal: false };

// In-flight `AbortController`s keyed by request (`window:${offset}`,
// `bootstrap`, `refresh`, `filterValues`), kept outside store state because
// Pinia's reactivity breaks native abort objects.
const inFlightControllers = new Map<string, AbortController>();
const FILTER_VALUES_KEY = "filterValues";
// The scope key the in-flight `filterValues` request was made for.
let filterValuesFetchScope: string | null = null;

// A failed window is only refetched when `fetchWindowAt` is called for it
// again, which for a static viewport (no scroll) never happens on its own.
// So a transient failure would strand up to `WINDOW_SIZE` visible cards as
// skeletons. To self-heal, a failed window schedules a bounded, backing-off
// retry; `retryTimers` holds the pending timeouts (keyed by offset) and
// `retryCounts` the attempts so far. Both are cleared by `abortAllInFlight`
// on any gallery-context switch so we never retry against a stale context.
const RETRY_BACKOFF_MS = 2000;
const MAX_WINDOW_RETRIES = 3;
const retryTimers = new Map<number, ReturnType<typeof setTimeout>>();
const retryCounts = new Map<number, number>();

function clearRetry(offset: number) {
  const timer = retryTimers.get(offset);
  if (timer !== undefined) clearTimeout(timer);
  retryTimers.delete(offset);
  retryCounts.delete(offset);
}

// Ceiling on concurrently in-flight window fetches. Windowing already
// collapses the old per-card request storm ~72x, but two or more users
// fast-scrolling a large library can still line up several windows at once
// against a backend that defaults to a single worker. This bounds how many
// hit the server simultaneously per client; windows over the ceiling wait in
// `queuedWindows` (FIFO) and drain as slots free up. Cleared by
// `abortAllInFlight` on any gallery-context switch.
const MAX_CONCURRENT_WINDOWS = 4;
const queuedWindows: number[] = [];

function clearQueue() {
  queuedWindows.length = 0;
}

function abortAllInFlight(keep?: string) {
  for (const [key, ctrl] of inFlightControllers) {
    if (key === keep) continue;
    ctrl.abort();
    inFlightControllers.delete(key);
  }
  for (const timer of retryTimers.values()) clearTimeout(timer);
  retryTimers.clear();
  retryCounts.clear();
  clearQueue();
}

// Abort a single in-flight window fetch. The rejected request is caught
// as a cancel in `fetchWindowAt` (no `failedWindows` entry, no retry) and
// its `finally` clears the pending/controller bookkeeping.
function cancelWindow(offset: number) {
  const ctrl = inFlightControllers.get(`window:${offset}`);
  if (ctrl) ctrl.abort();
}

// Apply items to `byPosition` in row-sized batches with a rAF yield
// between batches. Each Map.set() invalidates Vue's per-key dep, and
// when many cards are in the viewport / overscan zone they all
// re-render in the same microtask flush, synchronously, on the main
// thread. With dozens of items landing back-to-back (initial window,
// or rapid-fire background fill), the flush can run >30ms and queued
// input events (jump strip clicks especially) miss their frame.
//
// Yielding every `BATCH_SIZE` items lets the browser paint the new
// cards AND dispatch any pending input between batches. We pick 8 as
// the default: one row's worth, so a per-row dwell fetch (8 items)
// stays a single batch (no extra frames), while a 72-item window
// becomes 9 small batches that each fit comfortably in a frame.
const APPLY_BATCH_SIZE = 8;

function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame !== "undefined") {
      requestAnimationFrame(() => resolve());
    } else {
      setTimeout(resolve, 0);
    }
  });
}

async function applyItemsBatched(
  byPosition: Map<number, SimpleRom>,
  entries: [position: number, rom: SimpleRom][],
  isStillRelevant: () => boolean,
): Promise<void> {
  for (let i = 0; i < entries.length; i += APPLY_BATCH_SIZE) {
    if (!isStillRelevant()) return;
    const end = Math.min(i + APPLY_BATCH_SIZE, entries.length);
    for (let j = i; j < end; j++) {
      const [position, rom] = entries[j]!;
      byPosition.set(position, rom);
    }
    if (end < entries.length) await nextFrame();
  }
}

/** Pair each rom of a window fetched by id with its position in the index.
 * The backend drops ids that went missing or hidden since the index was
 * built, so the response can't be placed by sequence. */
export function placeById(
  items: SimpleRom[],
  ids: number[],
  baseOffset: number,
): [number, SimpleRom][] {
  const positionOf = new Map(ids.map((id, i) => [id, baseOffset + i]));
  return items.flatMap((rom): [number, SimpleRom][] => {
    const position = positionOf.get(rom.id);
    return position === undefined ? [] : [[position, rom]];
  });
}

/** Which whole-library sidecars a bootstrap asks the backend to compute.
 * Each one is a scan over the full result set, so a surface that renders
 * none of them (the Settings "Missing" tab: no filter drawer, no jump strip,
 * and a scroller sized off `total` alone) opts out rather than paying for
 * lists it discards. Omitted flags keep the backend's default (`true`). */
export interface SidecarOptions {
  withCharIndex?: boolean;
  withRomIdIndex?: boolean;
}

interface State {
  currentPlatform: Platform | null;
  currentCollection: Collection | null;
  currentVirtualCollection: VirtualCollection | null;
  currentSmartCollection: SmartCollection | null;
  /** True while the global Search view owns the gallery. Distinct from
   * the platform/collection scopes (those carry an entity); search has
   * no entity, just a free-text term in `galleryFilter.searchTerm`.
   * Drives `onGalleryView` so `groupByMetaId` applies on Search too.
   * MissingGamesSection (Settings) intentionally leaves this `false`
   * so each missing file shows as its own row, never collapsed. */
  currentSearch: boolean;
  total: number;
  // The request the displayed result was built from. Fetches for more of it
  // reuse this, so they stay consistent while a refresh for new filters runs.
  resultParams: RequestParams | null;
  // Bumped whenever a different result replaces the displayed one.
  resultEpoch: number;
  charIndex: Record<string, number>;
  // The order `charIndex` was built for, which leads `orderBy` while a
  // refresh for a new sort is in flight.
  charIndexOrderBy: GalleryOrderKey | null;
  romIdIndex: number[];
  byPosition: Map<number, SimpleRom>;
  loadedWindows: Set<number>;
  pendingWindows: Set<number>;
  failedWindows: Set<number>;
  // True until the very first metadata bootstrap (or fetchWindow(0))
  // resolves: view shows a skeleton hero/skeleton rows during this
  // phase.
  initialFetching: boolean;
  /** True while the first fetch waits for the platform list to load. */
  awaitingPlatforms: boolean;
  // True once the bootstrap or the first window set `total`, `charIndex` and
  // `romIdIndex`. Gates the bootstrap dedup, since a bootstrap loads no window.
  metadataLoaded: boolean;
  // The scope the filter drawer's lists were fetched for, as a JSON key, or
  // null when the loaded lists belong to no scope.
  filterValuesScopeKey: string | null;
  // Set when the library or the gallery context changes, so the lists have to
  // be fetched again.
  filterValuesStale: boolean;
  filterValuesLoading: boolean;
  // True while a whole-result select-all fetch is in flight.
  selectingAll: boolean;
  // True while `refreshResults` refetches: the previous result stays on
  // screen until the new first page replaces it.
  refreshing: boolean;
  // Whether the last answer to an unset sort came back in relevance order,
  // which the backend signals with no letter positions. Kept across refetches.
  relevanceLed: boolean;
  // Order params: gallery-list scoped. `null` leaves the order to the
  // backend, which ranks a search by relevance.
  orderBy: GalleryOrderKey | null;
  orderDir: GalleryOrderDir;
}

const defaults = (): State => ({
  currentPlatform: null,
  currentCollection: null,
  currentVirtualCollection: null,
  currentSmartCollection: null,
  currentSearch: false,
  total: 0,
  resultParams: null,
  resultEpoch: 0,
  charIndex: {},
  charIndexOrderBy: null,
  romIdIndex: [],
  byPosition: new Map(),
  loadedWindows: new Set(),
  pendingWindows: new Set(),
  failedWindows: new Set(),
  initialFetching: false,
  awaitingPlatforms: false,
  metadataLoaded: false,
  filterValuesScopeKey: null,
  filterValuesStale: false,
  filterValuesLoading: false,
  selectingAll: false,
  refreshing: false,
  relevanceLed: false,
  orderBy: DEFAULT_ORDER_BY,
  orderDir: DEFAULT_ORDER_DIR,
});

type RequestParams = Omit<GetRomsParams, "signal">;

function alignToWindow(offset: number): number {
  return Math.floor(offset / WINDOW_SIZE) * WINDOW_SIZE;
}

/** The fields of `params` the filter drawer's option lists depend on. */
function filterValuesScope(
  params: RequestParams,
): Required<FilterValuesParams> {
  const platformIds = params.platformIds?.length ? params.platformIds : null;
  // Written like `buildGetRomsQuery` sends them, so equal requests share a key.
  return {
    searchTerm: params.searchTerm || null,
    platformIds,
    platformsLogic: platformIds ? (params.platformsLogic ?? null) : null,
    collectionId: params.collectionId ?? null,
    virtualCollectionId: params.virtualCollectionId ?? null,
    smartCollectionId: params.smartCollectionId ?? null,
  };
}

/** Keep a grouped row's total, which single-ROM responses leave out. */
function withGroupPlayTime(rom: SimpleRom, cached: SimpleRom): SimpleRom {
  if (rom.group_play_time_ms != null || cached.group_play_time_ms == null) {
    return rom;
  }
  const added =
    (rom.rom_user?.play_time_ms ?? 0) - (cached.rom_user?.play_time_ms ?? 0);
  return { ...rom, group_play_time_ms: cached.group_play_time_ms + added };
}

export default defineStore("v2GalleryRoms", {
  state: () => defaults(),

  getters: {
    onGalleryView: (state) =>
      !!(
        state.currentPlatform ||
        state.currentCollection ||
        state.currentVirtualCollection ||
        state.currentSmartCollection ||
        state.currentSearch
      ),
    /** True when at least the first window has loaded. */
    hasInitial: (state) => state.loadedWindows.size > 0,
    /** The order the backend applied: null for relevance, and an unset sort
     * it kept by name reads as name. */
    effectiveOrderBy: (state): GalleryOrderKey | null =>
      state.orderBy ?? (state.relevanceLed ? null : DEFAULT_ORDER_BY),
    /** The full ordered id list of the current filtered result, or null
     * while it is unknown (off the gallery view, or bootstrap pending). */
    filteredRomIds(): number[] | null {
      return this.onGalleryView && this.metadataLoaded ? this.romIdIndex : null;
    },
  },

  actions: {
    setCurrentPlatform(platform: Platform | null) {
      this.currentPlatform = platform;
    },
    setCurrentCollection(collection: Collection | null) {
      this.currentCollection = collection;
    },
    setCurrentVirtualCollection(collection: VirtualCollection | null) {
      this.currentVirtualCollection = collection;
    },
    setCurrentSmartCollection(collection: SmartCollection | null) {
      this.currentSmartCollection = collection;
    },

    /** An unset sort orders by relevance, which has no direction. */
    setOrderBy(key: GalleryOrderKey | null) {
      this.orderBy = key;
      if (key === null) this.orderDir = DEFAULT_ORDER_DIR;
    },
    setOrderDir(dir: GalleryOrderDir) {
      this.orderDir = dir;
    },

    /** Read a ROM at a position, or null if its window hasn't been
     * loaded yet. Returns null without triggering a fetch; fetching is
     * the view's responsibility (driven by row visibility). */
    getRomAt(position: number): SimpleRom | null {
      return this.byPosition.get(position) ?? null;
    },

    /** Find a loaded ROM by id, or null. Scans the sparse `byPosition`
     * window cache: used to seed the player hero cover synchronously on a
     * direct gallery→play so the shared-element morph has a target. */
    getRomById(id: number): SimpleRom | null {
      for (const rom of this.byPosition.values()) {
        if (rom.id === id) return rom;
      }
      return null;
    },

    /** Drop everything tied to the previous gallery context but keep
     * order-by / order-dir. Call before switching platform / collection
     * or when filters change. */
    resetGallery() {
      abortAllInFlight();
      this.currentPlatform = null;
      this.currentCollection = null;
      this.currentVirtualCollection = null;
      this.currentSmartCollection = null;
      this.currentSearch = false;
      this.total = 0;
      this.resultParams = null;
      this.resultEpoch++;
      this.charIndex = {};
      this.romIdIndex = [];
      this.byPosition = new Map();
      this.loadedWindows = new Set();
      this.pendingWindows = new Set();
      this.failedWindows = new Set();
      this.initialFetching = false;
      this.awaitingPlatforms = false;
      this.metadataLoaded = false;
      this.filterValuesStale = true;
      this.selectingAll = false;
      this.refreshing = false;
      this.relevanceLed = false;
    },

    /** Keep the gallery loading until the platform list has loaded, so the
     * platforms in a link apply before the first fetch. A failed load ends the wait. */
    async awaitPlatforms() {
      const platformsStore = storePlatforms();
      if (platformsStore.allPlatforms.length > 0) return;
      this.awaitingPlatforms = true;
      await platformsStore.fetchPlatforms().catch(() => {});
      // Lets the platform filter from the URL apply, which starts the fetch.
      await nextTick();
      this.awaitingPlatforms = false;
    },

    /** Drop the loaded windows but keep the gallery context. */
    invalidateWindows() {
      abortAllInFlight();
      this.total = 0;
      this.resultParams = null;
      this.resultEpoch++;
      this.charIndex = {};
      this.romIdIndex = [];
      this.byPosition = new Map();
      this.loadedWindows = new Set();
      this.pendingWindows = new Set();
      this.failedWindows = new Set();
      this.initialFetching = false;
      this.metadataLoaded = false;
      this.filterValuesStale = true;
      this.selectingAll = false;
      this.refreshing = false;
    },

    /** Refetch the first page and its metadata in one request, keeping the
     * previous result on screen until it swaps in whole.
     *
     * Args:
     *   commit: Runs the swap, e.g. inside a view transition. The swap is a
     *     no-op, returning false, once a newer refresh supersedes it.
     *
     * Returns:
     *   Whether the new result was applied (false when superseded). */
    async refreshResults(
      commit: (apply: () => boolean) => void | Promise<void> = (apply) => {
        apply();
      },
    ): Promise<boolean> {
      const ctrlKey = "refresh";
      inFlightControllers.get(ctrlKey)?.abort();
      this.refreshing = true;

      const galleryFilter = storeGalleryFilter();
      const params = this._buildRequestParams(galleryFilter, 0);
      const controller = new AbortController();
      inFlightControllers.set(ctrlKey, controller);
      // A newer refresh or any context switch replaces or drops this entry.
      const isCurrent = () => inFlightControllers.get(ctrlKey) === controller;

      try {
        const response = await romApi.getRoms({
          ...params,
          signal: controller.signal,
        });
        if (!isCurrent()) return false;
        const data = response.data;
        let applied = false;
        await commit(() => {
          if (!isCurrent()) return false;
          // Window and select-all fetches for the old result end with it. The
          // filter values follow the scope, which `fetchFilterValues` checks.
          abortAllInFlight(FILTER_VALUES_KEY);
          this.pendingWindows = new Set();
          this.failedWindows = new Set();
          this.initialFetching = false;
          this.selectingAll = false;
          const next = new Map<number, SimpleRom>();
          data.items.forEach((rom, i) => next.set(i, rom));
          this.charIndex = {};
          this.romIdIndex = [];
          this._applyMetadata(data);
          this.byPosition = next;
          this.loadedWindows = new Set([0]);
          this.resultParams = { ...params };
          this.resultEpoch++;
          this.refreshing = false;
          applied = true;
          return true;
        });
        return applied;
      } catch (err) {
        if (axios.isCancel(err)) return false;
        if (!isCurrent()) return false;
        console.error("[v2GalleryRoms] refresh fetch failed", err);
        // The skeleton path's window retries take over.
        this.invalidateWindows();
        void this.fetchInitialMetadata();
        return false;
      } finally {
        if (isCurrent()) {
          inFlightControllers.delete(ctrlKey);
          this.refreshing = false;
        }
      }
    },

    /** The displayed result's request at `offset`, snapshotting the live
     * filters when no result is displayed yet. */
    _resultRequest(offset: number): RequestParams {
      if (!this.resultParams) {
        this.resultParams = this._buildRequestParams(storeGalleryFilter(), 0);
      }
      return { ...this.resultParams, offset };
    },

    _buildRequestParams(galleryFilter: GalleryFilterStore, offset: number) {
      // Determine platform IDs from the gallery context, falling back to
      // the gallery-filter store's platform multi-select.
      let platformIds: number[] | null = null;
      // Only the multi-select can exclude; a platform route always includes.
      let platformsLogic: PlatformFilterLogic = "any";
      if (this.currentPlatform) {
        platformIds = [this.currentPlatform.id];
      } else if (galleryFilter.selectedPlatforms.length > 0) {
        platformIds = galleryFilter.selectedPlatforms.map((p) => p.id);
        platformsLogic = galleryFilter.platformsLogic;
      } else if (galleryFilter.selectedPlatform) {
        platformIds = [galleryFilter.selectedPlatform.id];
      }
      return {
        searchTerm: galleryFilter.searchTerm,
        platformIds,
        platformsLogic,
        collectionId: this.currentCollection?.id ?? null,
        virtualCollectionId: this.currentVirtualCollection?.id ?? null,
        smartCollectionId: this.currentSmartCollection?.id ?? null,
        limit: WINDOW_SIZE,
        offset,
        orderBy: this.orderBy ?? "",
        orderDir: this.orderDir,
        groupByMetaId: useUISettings().groupRoms.value && this.onGalleryView,
        filterMatched: galleryFilter.filterMatched,
        filterFavorites: galleryFilter.filterFavorites,
        filterDuplicates: galleryFilter.filterDuplicates,
        filterPlayables: galleryFilter.filterPlayables,
        filterRA: galleryFilter.filterRA,
        filterSaves: galleryFilter.filterSaves,
        filterStates: galleryFilter.filterStates,
        filterSoundtrack: galleryFilter.filterSoundtrack,
        filterMissing: galleryFilter.filterMissing,
        filterPhysical: galleryFilter.filterPhysical,
        filterOwnedOnSteam: galleryFilter.filterOwnedOnSteam,
        filterVerified: galleryFilter.filterVerified,
        selectedGenres: galleryFilter.selectedGenres,
        selectedFranchises: galleryFilter.selectedFranchises,
        selectedCollections: galleryFilter.selectedCollections,
        selectedCompanies: galleryFilter.selectedCompanies,
        selectedPublishers: galleryFilter.selectedPublishers,
        selectedDevelopers: galleryFilter.selectedDevelopers,
        selectedAgeRatings: galleryFilter.selectedAgeRatings,
        selectedRegions: galleryFilter.selectedRegions,
        selectedLanguages: galleryFilter.selectedLanguages,
        selectedPlayerCounts: galleryFilter.selectedPlayerCounts,
        selectedMetadataProviders: galleryFilter.selectedMetadataProviders,
        selectedTags: galleryFilter.selectedTags,
        selectedReleaseTypes: galleryFilter.selectedReleaseTypes,
        selectedStatuses: galleryFilter.selectedStatuses,
        genresLogic: galleryFilter.genresLogic,
        franchisesLogic: galleryFilter.franchisesLogic,
        collectionsLogic: galleryFilter.collectionsLogic,
        companiesLogic: galleryFilter.companiesLogic,
        publishersLogic: galleryFilter.publishersLogic,
        developersLogic: galleryFilter.developersLogic,
        ageRatingsLogic: galleryFilter.ageRatingsLogic,
        regionsLogic: galleryFilter.regionsLogic,
        languagesLogic: galleryFilter.languagesLogic,
        statusesLogic: galleryFilter.statusesLogic,
        playerCountsLogic: galleryFilter.playerCountsLogic,
        metadataProvidersLogic: galleryFilter.metadataProvidersLogic,
        tagsLogic: galleryFilter.tagsLogic,
        releaseTypesLogic: galleryFilter.releaseTypesLogic,
        hltbMainStoryMin: playtimeHoursToSeconds(
          galleryFilter.selectedLengthMinHours,
        ),
        hltbMainStoryMax: playtimeHoursToSeconds(
          galleryFilter.selectedLengthMaxHours,
        ),
        releaseYearMin: galleryFilter.selectedReleaseYearMin,
        releaseYearMax: galleryFilter.selectedReleaseYearMax,
        averageRatingMin: galleryFilter.selectedRatingMin,
        averageRatingMax: galleryFilter.selectedRatingMax,
      };
    },

    /** Apply the metadata side effects from a `getRoms` response: total,
     * char_index and rom_id_index. Shared by `fetchWindowAt(0)` and the
     * lightweight `fetchInitialMetadata()` bootstrap. */
    _applyMetadata(data: GetRomsResponse, sidecars: SidecarOptions = {}) {
      if (data.total !== null && data.total !== undefined) {
        this.total = data.total;
      }
      // A skipped sidecar comes back empty but truthy, so applying it would
      // blank whatever a previous fetch populated (same trap `fetchWindowAt`
      // guards with `withAggregations`).
      if (sidecars.withCharIndex !== false && data.char_index) {
        this.charIndex = data.char_index;
        this.relevanceLed =
          this.orderBy === null &&
          this.total > 0 &&
          Object.keys(data.char_index).length === 0;
        this.charIndexOrderBy = this.effectiveOrderBy;
      }
      if (sidecars.withRomIdIndex !== false && data.rom_id_index) {
        this.romIdIndex = data.rom_id_index;
      }
      this.metadataLoaded = true;
    },

    /** Put the filter drawer's option lists into the filter store; a missing
     * list empties it. */
    _applyFilterValues(values: Partial<RomFiltersDict>) {
      const galleryFilter = storeGalleryFilter();
      const platformsStore = storePlatforms();
      if (galleryFilter.filterPlatforms.length === 0) {
        const platformIds = values.platforms ?? [];
        galleryFilter.setFilterPlatforms(
          platformsStore.allPlatforms.filter((p) => platformIds.includes(p.id)),
        );
      }
      galleryFilter.setFilterCollections(values.collections);
      galleryFilter.setFilterGenres(values.genres);
      galleryFilter.setFilterFranchises(values.franchises);
      galleryFilter.setFilterCompanies(values.companies);
      galleryFilter.setFilterPublishers(values.publishers);
      galleryFilter.setFilterDevelopers(values.developers);
      galleryFilter.setFilterAgeRatings(values.age_ratings);
      galleryFilter.setFilterRegions(values.regions);
      galleryFilter.setFilterLanguages(values.languages);
      galleryFilter.setFilterPlayerCounts(values.player_counts);
      galleryFilter.setFilterTags(values.tags);
      galleryFilter.setFilterReleaseTypes(values.release_types);
    },

    /** Lightweight bootstrap: fetch only the gallery's metadata (total,
     * char_index and rom_id_index) without loading any items. Sizes the
     * virtualiser (via `total`) before any window lands, so both layouts
     * can render skeleton rows immediately and then hydrate them through
     * the viewport-driven `fetchWindowAt` sync.
     *
     * The backend's `limit` minimum is 1, so we still pay for one
     * `SimpleRomSchema` build server-side, but the item is discarded
     * client-side.
     *
     * `sidecars` opts out of the aggregates the caller doesn't render; the
     * backend then serves `total` from a plain COUNT instead of a full
     * ordered id scan. */
    async fetchInitialMetadata(sidecars: SidecarOptions = {}): Promise<void> {
      if (this.metadataLoaded) return;
      if (this.initialFetching) return;
      if (this.refreshing) return;

      this.initialFetching = true;

      const params = this._resultRequest(0);
      const ctrlKey = "bootstrap";
      const controller = new AbortController();
      inFlightControllers.set(ctrlKey, controller);

      try {
        const response = await romApi.getRoms({
          ...params,
          ...sidecars,
          limit: 1,
          signal: controller.signal,
        });
        // Re-check that this bootstrap is still the relevant one:
        // invalidateWindows / resetGallery may have aborted us and a
        // newer bootstrap may have replaced our entry under the same key.
        // Identity comparison avoids applying stale metadata in that race.
        if (inFlightControllers.get(ctrlKey) !== controller) return;
        this._applyMetadata(response.data, sidecars);
      } catch (err) {
        if (axios.isCancel(err)) return;
        console.error("[v2GalleryRoms] bootstrap fetch failed", err);
      } finally {
        if (inFlightControllers.get(ctrlKey) === controller) {
          inFlightControllers.delete(ctrlKey);
          this.initialFetching = false;
        }
      }
    },

    /** Fetch the filter drawer's option lists for the displayed result's
     * scope, unless the loaded lists already match it. */
    async fetchFilterValues(): Promise<void> {
      const ctrlKey = FILTER_VALUES_KEY;
      if (!this.metadataLoaded) return;
      const scope = filterValuesScope(this._resultRequest(0));
      const scopeKey = JSON.stringify(scope);
      if (this.filterValuesScopeKey === scopeKey && !this.filterValuesStale) {
        return;
      }
      const inFlight = inFlightControllers.get(ctrlKey);
      if (inFlight) {
        if (filterValuesFetchScope === scopeKey) return;
        // A refresh does not abort this request, so a superseded scope's
        // response would otherwise land and block the current one.
        inFlight.abort();
      }

      // Another scope's lists would offer values this result cannot match.
      if (
        this.filterValuesScopeKey !== null &&
        this.filterValuesScopeKey !== scopeKey
      ) {
        this._applyFilterValues({});
        this.filterValuesScopeKey = null;
      }

      const controller = new AbortController();
      inFlightControllers.set(ctrlKey, controller);
      filterValuesFetchScope = scopeKey;
      this.filterValuesLoading = true;
      try {
        const response = await romApi.getFilterValues({
          ...scope,
          signal: controller.signal,
        });
        if (inFlightControllers.get(ctrlKey) !== controller) return;
        this._applyFilterValues(response.data);
        this.filterValuesScopeKey = scopeKey;
        this.filterValuesStale = false;
      } catch (err) {
        if (axios.isCancel(err)) return;
        console.error("[v2GalleryRoms] filter values fetch failed", err);
      } finally {
        const current = inFlightControllers.get(ctrlKey);
        if (current === controller) inFlightControllers.delete(ctrlKey);
        // A superseding request keeps the flag; a bare abort clears it.
        if (current === controller || current === undefined) {
          this.filterValuesLoading = false;
        }
      }
    },

    /** Fetch the window that contains `position` (rounding down to the
     * window grid). Dedupes against pending / loaded windows. The very
     * first window also seeds `total` and `charIndex`. */
    async fetchWindowAt(position: number): Promise<void> {
      if (position < 0) return;
      const offset = alignToWindow(position);
      // Total is unknown for offset 0; for any non-initial offset, refuse
      // to fetch past total.
      if (this.total > 0 && offset >= this.total) return;
      if (this.loadedWindows.has(offset)) return;
      if (this.pendingWindows.has(offset)) return;

      // Concurrency cap: if every slot is busy, park this window and let a
      // settling fetch drain it (see `MAX_CONCURRENT_WINDOWS`). Offset 0 is
      // the initial window and is never queued (nothing is in flight yet).
      if (offset !== 0 && this.pendingWindows.size >= MAX_CONCURRENT_WINDOWS) {
        if (!queuedWindows.includes(offset)) queuedWindows.push(offset);
        return;
      }
      // Starting now: drop any queue entry so the drain loop won't re-run it.
      const queuedAt = queuedWindows.indexOf(offset);
      if (queuedAt !== -1) queuedWindows.splice(queuedAt, 1);

      this.pendingWindows.add(offset);
      this.failedWindows.delete(offset);
      if (offset === 0 && !this.metadataLoaded) this.initialFetching = true;

      const params = this._resultRequest(offset);
      const ctrlKey = `window:${offset}`;
      const controller = new AbortController();
      inFlightControllers.set(ctrlKey, controller);

      // Later windows skip the indexes and total the bootstrap already loaded, and
      // must not re-apply them: a skipped char index comes back as an empty object.
      const withAggregations = !this.metadataLoaded;
      // With the whole ordered index in hand, a window loads by id and the
      // backend skips the filtered, offset-paged query.
      const windowIds =
        !withAggregations &&
        this.romIdIndex.length > 0 &&
        this.romIdIndex.length === this.total
          ? this.romIdIndex.slice(offset, offset + WINDOW_SIZE)
          : null;

      try {
        const response = await romApi.getRoms({
          ...params,
          ...(withAggregations ? {} : SKIP_AGGREGATES),
          ...(windowIds ? { romIds: windowIds } : {}),
          signal: controller.signal,
        });
        // Re-check identity: invalidateWindows / resetGallery / a context
        // switch may have run while we were waiting, and a fresh fetch may
        // already own this offset. Compare the controller rather than
        // `pendingWindows` membership (which a replacement fetch re-adds)
        // so we never apply stale data over the new context.
        if (inFlightControllers.get(ctrlKey) !== controller) return;

        const data = response.data;
        // Only apply the full metadata when this window actually fetched the
        // aggregations (a window reached before the bootstrap resolved).
        // Otherwise char_index comes back empty and would clobber what the
        // bootstrap populated; `total` comes back null and the guard below
        // leaves the established size alone.
        if (offset === 0 && withAggregations) {
          this._applyMetadata(data);
        } else if (data.total !== null && data.total !== undefined) {
          this.total = data.total;
        }

        // Place items at their absolute positions (offset .. offset + N).
        // We rely on Vue 3's reactive Map: `set(k, v)` triggers per-key
        // dependents. Earlier passes reassigned `this.byPosition` to a
        // new Map after each window, which DEFEATED that: every
        // `getRomAt(p)` reader was invalidated, and the gallery
        // virtualItems computed (which iterates positions) had to
        // rebuild end-to-end on every window response. That blocked the
        // event loop hard enough to freeze the scroller. Mutating in
        // place keeps the dependents narrow: only positions that just
        // resolved trigger a re-render.
        //
        // Batched + frame-yielded: 72 sets in one microtask block the
        // main thread long enough that jump strip clicks queued during
        // the flush miss their frame. `applyItemsBatched` pauses every
        // row (8 items) so input dispatches between paints.
        await applyItemsBatched(
          this.byPosition,
          windowIds
            ? placeById(data.items, windowIds, offset)
            : data.items.map((rom, i): [number, SimpleRom] => [
                offset + i,
                rom,
              ]),
          () => inFlightControllers.get(ctrlKey) === controller,
        );

        // A context switch during the frame-yielded apply may have
        // superseded us partway through. Marking the window loaded now would
        // leave it partially applied yet skipped by later syncs, leaving permanent
        // skeletons for the fresh context. Bail unless we're still current.
        if (inFlightControllers.get(ctrlKey) !== controller) return;

        this.loadedWindows.add(offset);
        // Recovered: drop any retry bookkeeping for this window.
        clearRetry(offset);
      } catch (err) {
        // An explicit abort isn't a failure, so keep `failedWindows`
        // clean so the window is eligible to refetch under the new
        // gallery context without the UI flagging it as broken.
        if (axios.isCancel(err)) return;
        // A late error for a window a newer fetch already owns isn't ours to
        // record or retry against the current context.
        if (inFlightControllers.get(ctrlKey) !== controller) return;
        this.failedWindows.add(offset);
        // Surface in console; UI keeps the skeletons in place until the
        // retry below (or a viewport / gallery-state change) refetches.
        console.error("[v2GalleryRoms] window fetch failed", offset, err);
        // Self-heal a stranded viewport: schedule a bounded, backing-off
        // refetch so a transient blip doesn't leave the window's cards as
        // skeletons until the user happens to scroll.
        const attempts = retryCounts.get(offset) ?? 0;
        if (attempts < MAX_WINDOW_RETRIES && !retryTimers.has(offset)) {
          retryCounts.set(offset, attempts + 1);
          const timer = setTimeout(
            () => {
              retryTimers.delete(offset);
              void this.fetchWindowAt(offset);
            },
            RETRY_BACKOFF_MS * (attempts + 1),
          );
          retryTimers.set(offset, timer);
        }
      } finally {
        if (inFlightControllers.get(ctrlKey) === controller) {
          inFlightControllers.delete(ctrlKey);
          this.pendingWindows.delete(offset);
          if (offset === 0) this.initialFetching = false;
          // A slot freed up, so start the next queued window, if any.
          this._drainWindowQueue();
        }
      }
    },

    /** Fetch every ROM of the current filtered result in backend-capped
     * pages, for the whole-result "select all".
     *
     * Returns:
     *   The full result set, or null when aborted or superseded.
     *   Non-cancel errors are rethrown for the caller to surface. */
    async fetchAllFilteredRoms(): Promise<SimpleRom[] | null> {
      // The filters only scope the query on the gallery view; anywhere
      // else the params would silently describe the whole library.
      if (!this.onGalleryView) return null;
      const params = this._resultRequest(0);
      const ctrlKey = "select-all";
      // A re-trigger supersedes the previous run.
      inFlightControllers.get(ctrlKey)?.abort();
      const controller = new AbortController();
      inFlightControllers.set(ctrlKey, controller);
      this.selectingAll = true;

      try {
        const all: SimpleRom[] = [];
        let page: SimpleRom[];
        do {
          const response = await romApi.getRoms({
            ...params,
            ...SKIP_AGGREGATES,
            limit: SELECT_ALL_PAGE_SIZE,
            offset: all.length,
            signal: controller.signal,
          });
          if (inFlightControllers.get(ctrlKey) !== controller) return null;
          page = response.data.items;
          for (const rom of page) all.push(rom);
        } while (page.length === SELECT_ALL_PAGE_SIZE);
        return all;
      } catch (err) {
        if (axios.isCancel(err)) return null;
        throw err;
      } finally {
        const current = inFlightControllers.get(ctrlKey);
        if (current === controller) inFlightControllers.delete(ctrlKey);
        // A newer run owns the flag; an external abort cleared the map.
        if (current === controller || current === undefined) {
          this.selectingAll = false;
        }
      }
    },

    /** Start queued windows as in-flight slots free up. Called from a
     * window fetch's `finally`; the cap in `fetchWindowAt` guards the
     * ceiling, so this just feeds it the next parked offset. */
    _drainWindowQueue() {
      while (
        queuedWindows.length > 0 &&
        this.pendingWindows.size < MAX_CONCURRENT_WINDOWS
      ) {
        const next = queuedWindows.shift();
        if (next === undefined) break;
        if (this.loadedWindows.has(next) || this.pendingWindows.has(next)) {
          continue;
        }
        void this.fetchWindowAt(next);
      }
    },

    /** Reconcile in-flight window fetches with the currently visible
     * positions. Starts any window covering a visible position (deduped
     * inside `fetchWindowAt`) and aborts any in-flight or retry-pending
     * window that no longer covers one. Without the abort, scrolling
     * through a large library would leave every window it passed
     * downloading and applying in the background: the exact wasted
     * network / backend / render work this store exists to avoid on
     * low-power devices. Driven by the shell's debounced viewport sync. */
    syncVisibleWindows(positions: Iterable<number>) {
      const wanted = new Set<number>();
      for (const p of positions) {
        if (p < 0) continue;
        if (this.total > 0 && p >= this.total) continue;
        wanted.add(alignToWindow(p));
      }
      // Cancel windows that drifted out of view. Snapshot first: aborting
      // settles a fetch's `finally` (which mutates these sets) on a later
      // microtask, but iterate a copy to stay safe regardless.
      for (const offset of [...this.pendingWindows]) {
        if (!wanted.has(offset)) cancelWindow(offset);
      }
      for (const offset of [...retryTimers.keys()]) {
        if (!wanted.has(offset)) clearRetry(offset);
      }
      // Drop parked windows that scrolled out of view before getting a slot.
      for (let i = queuedWindows.length - 1; i >= 0; i--) {
        if (!wanted.has(queuedWindows[i]!)) queuedWindows.splice(i, 1);
      }
      for (const offset of wanted) {
        void this.fetchWindowAt(offset);
      }
    },

    /** Abort every in-flight window fetch + pending retry without wiping
     * the loaded cache. The shell calls this when the gallery unmounts so
     * navigating away mid-scroll doesn't leave downloads running; a
     * return to the same gallery still reuses `loadedWindows`. */
    abortInFlight() {
      // An unfinished refresh leaves the old result under the new filters.
      if (this.refreshing) {
        this.invalidateWindows();
        return;
      }
      abortAllInFlight();
      this.pendingWindows = new Set();
      this.initialFetching = false;
    },

    /** Apply (in place) an updated ROM to whatever position currently
     * holds it: used by edit / favourite / status flows. Mutating
     * via `set(pos, rom)` on the reactive Map triggers only the
     * dependents reading that specific position. */
    update(rom: SimpleRom) {
      for (const [pos, existing] of this.byPosition) {
        if (existing.id === rom.id) {
          this.byPosition.set(pos, withGroupPlayTime(rom, existing));
          return;
        }
      }
    },

    /** Reconcile the gallery after ROMs are deleted. */
    remove(roms: SimpleRom[]) {
      if (this.currentPlatform) {
        const removedFromPlatform = roms.filter(
          (rom) => rom.platform_id === this.currentPlatform?.id,
        ).length;
        this.currentPlatform = {
          ...this.currentPlatform,
          rom_count: Math.max(
            0,
            this.currentPlatform.rom_count - removedFromPlatform,
          ),
        };
      }

      if (this.onGalleryView && roms.length > 0) {
        this.invalidateWindows();
        void this.fetchInitialMetadata();
      }
    },
  },
});
