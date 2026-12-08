// Smart-collection filter criteria helpers: single source of truth for
// the v2 "create from filters" + "display read-only criteria" flows.
//
// v1 had this serialization logic duplicated inside
// `components/common/Collection/Dialog/CreateSmartCollection.vue` (build)
// and inside `Gallery/AppBar/Collection/SmartCollectionInfoDrawer.vue`
// (display). The two paths drifted: build wrote arrays + `*_logic`
// keys, display rendered raw `key: value` chips ignoring the logic
// pair. Centralising it here means create + display agree, and any
// future surface (search-bar promo, gallery banner) gets both
// behaviours for free.
//
// `SmartFilterCriteria` is the JSON shape the backend expects on
// `filter_criteria`. It mirrors v1's serialization exactly so existing
// smart collections continue to load.
import type { Composer } from "vue-i18n";
import type { PlatformFilterLogic } from "@/stores/galleryFilter";
import type { Platform } from "@/stores/platforms";
import { formatPlaytimeBound, playtimeHoursToSeconds } from "@/utils/time";

export type FilterLogic = "any" | "all" | "none";

export interface SmartFilterCriteria {
  search_term?: string;
  platform_ids?: number[];
  /** Stored only as "none"; absent means the platforms are included. */
  platforms_logic?: PlatformFilterLogic;
  /** Captures "inside a regular collection" when the smart collection was
   *  created: so applying extra filters inside Castlevania produces a
   *  smart collection scoped to Castlevania, not the whole library. */
  collection_id?: number;
  virtual_collection_id?: string;
  smart_collection_id?: number;
  matched?: boolean;
  favorite?: boolean;
  duplicate?: boolean;
  playable?: boolean;
  has_ra?: boolean;
  has_saves?: boolean;
  has_states?: boolean;
  has_soundtrack?: boolean;
  missing?: boolean;
  physical?: boolean;
  verified?: boolean;
  genres?: string[];
  genres_logic?: FilterLogic;
  franchises?: string[];
  franchises_logic?: FilterLogic;
  collections?: string[];
  collections_logic?: FilterLogic;
  companies?: string[];
  companies_logic?: FilterLogic;
  publishers?: string[];
  publishers_logic?: FilterLogic;
  developers?: string[];
  developers_logic?: FilterLogic;
  age_ratings?: string[];
  age_ratings_logic?: FilterLogic;
  regions?: string[];
  regions_logic?: FilterLogic;
  languages?: string[];
  languages_logic?: FilterLogic;
  player_counts?: string[];
  player_counts_logic?: FilterLogic;
  metadata_providers?: string[];
  metadata_providers_logic?: FilterLogic;
  tags?: string[];
  tags_logic?: FilterLogic;
  selected_status?: string[];
  statuses_logic?: FilterLogic;
  /** HowLongToBeat main-story bounds in seconds, the unit `filter_roms` takes. */
  hltb_main_story_min?: number;
  hltb_main_story_max?: number;
  mame_mechanical?: boolean;
  mame_set_types?: string[];
  mame_set_types_logic?: FilterLogic;
  mame_sources?: string[];
  mame_sources_logic?: FilterLogic;
  mame_statuses?: string[];
  mame_statuses_logic?: FilterLogic;
  mame_orientations?: string[];
  mame_orientations_logic?: FilterLogic;
  mame_displays?: string[];
  mame_displays_logic?: FilterLogic;
  mame_controls?: string[];
  mame_controls_logic?: FilterLogic;
}

// Subset of `storeGalleryFilter`'s state shape that we read from.
// Declaring it explicitly here keeps this module decoupled from the
// store (utils don't import Pinia stores).
export interface GalleryFilterSnapshot {
  searchTerm: string | null;
  filterMatched: boolean | null;
  filterFavorites: boolean | null;
  filterDuplicates: boolean | null;
  filterPlayables: boolean | null;
  filterRA: boolean | null;
  filterSaves: boolean | null;
  filterStates: boolean | null;
  filterSoundtrack: boolean | null;
  filterMissing: boolean | null;
  filterPhysical: boolean | null;
  filterVerified: boolean | null;
  selectedPlatforms: Platform[];
  platformsLogic: PlatformFilterLogic;
  selectedGenres: string[];
  genresLogic: FilterLogic;
  selectedFranchises: string[];
  franchisesLogic: FilterLogic;
  selectedCollections: string[];
  collectionsLogic: FilterLogic;
  selectedCompanies: string[];
  companiesLogic: FilterLogic;
  selectedPublishers: string[];
  publishersLogic: FilterLogic;
  selectedDevelopers: string[];
  developersLogic: FilterLogic;
  selectedAgeRatings: string[];
  ageRatingsLogic: FilterLogic;
  selectedRegions: string[];
  regionsLogic: FilterLogic;
  selectedLanguages: string[];
  languagesLogic: FilterLogic;
  selectedPlayerCounts: string[];
  playerCountsLogic: FilterLogic;
  selectedMetadataProviders: string[];
  metadataProvidersLogic: FilterLogic;
  selectedTags: string[];
  tagsLogic: FilterLogic;
  selectedStatuses: string[];
  statusesLogic: FilterLogic;
  selectedLengthMinHours: number | null;
  selectedLengthMaxHours: number | null;
  filterMameMechanical: boolean | null;
  selectedMameSetTypes: string[];
  mameSetTypesLogic: FilterLogic;
  selectedMameSources: string[];
  mameSourcesLogic: FilterLogic;
  selectedMameStatuses: string[];
  mameStatusesLogic: FilterLogic;
  selectedMameOrientations: string[];
  mameOrientationsLogic: FilterLogic;
  selectedMameDisplays: string[];
  mameDisplaysLogic: FilterLogic;
  selectedMameControls: string[];
  mameControlsLogic: FilterLogic;
}

/**
 * Optional route-level context the user is currently navigating in.
 * These aren't toggles in the filter drawer (they come from the URL,
 * `/platform/:slug`, `/collection/:id`, …), but the smart collection
 * still needs to capture them so it stays scoped to that view.
 */
export interface GalleryContext {
  currentPlatform?: Platform | null;
  currentCollectionId?: number | null;
  currentVirtualCollectionId?: string | null;
  currentSmartCollectionId?: number | null;
}

/**
 * Serialize the active gallery filter state into the JSON shape the
 * backend stores on `smart_collection.filter_criteria`.
 *
 * `context` captures the route the user is on (platform / collection /
 * virtual / smart) so a smart collection created inside Castlevania
 * stays scoped to Castlevania, not the whole library.
 */
export function buildSmartFilterCriteria(
  snap: GalleryFilterSnapshot,
  context: GalleryContext = {},
): SmartFilterCriteria {
  const out: SmartFilterCriteria = {};

  if (snap.searchTerm) out.search_term = snap.searchTerm;

  // The route's platform wins, matching what the gallery requests.
  if (context.currentPlatform) {
    out.platform_ids = [context.currentPlatform.id];
  } else if (snap.selectedPlatforms.length > 0) {
    out.platform_ids = snap.selectedPlatforms.map((p) => p.id);
    if (snap.platformsLogic === "none") out.platforms_logic = "none";
  }

  if (context.currentCollectionId != null) {
    out.collection_id = context.currentCollectionId;
  }
  if (context.currentVirtualCollectionId != null) {
    out.virtual_collection_id = context.currentVirtualCollectionId;
  }
  if (context.currentSmartCollectionId != null) {
    out.smart_collection_id = context.currentSmartCollectionId;
  }

  // Tri-state filters: `false` is a real criterion ("show unmatched"),
  // only `null` means "not filtering on this".
  if (snap.filterMatched !== null) out.matched = snap.filterMatched;
  if (snap.filterFavorites !== null) out.favorite = snap.filterFavorites;
  if (snap.filterDuplicates !== null) out.duplicate = snap.filterDuplicates;
  if (snap.filterPlayables !== null) out.playable = snap.filterPlayables;
  if (snap.filterRA !== null) out.has_ra = snap.filterRA;
  if (snap.filterSaves !== null) out.has_saves = snap.filterSaves;
  if (snap.filterStates !== null) out.has_states = snap.filterStates;
  if (snap.filterSoundtrack !== null)
    out.has_soundtrack = snap.filterSoundtrack;
  if (snap.filterMissing !== null) out.missing = snap.filterMissing;
  if (snap.filterPhysical !== null) out.physical = snap.filterPhysical;
  if (snap.filterVerified !== null) out.verified = snap.filterVerified;

  if (snap.selectedGenres.length > 0) {
    out.genres = snap.selectedGenres;
    out.genres_logic = snap.genresLogic;
  }
  if (snap.selectedFranchises.length > 0) {
    out.franchises = snap.selectedFranchises;
    out.franchises_logic = snap.franchisesLogic;
  }
  if (snap.selectedCollections.length > 0) {
    out.collections = snap.selectedCollections;
    out.collections_logic = snap.collectionsLogic;
  }
  if (snap.selectedCompanies.length > 0) {
    out.companies = snap.selectedCompanies;
    out.companies_logic = snap.companiesLogic;
  }
  if (snap.selectedPublishers.length > 0) {
    out.publishers = snap.selectedPublishers;
    out.publishers_logic = snap.publishersLogic;
  }
  if (snap.selectedDevelopers.length > 0) {
    out.developers = snap.selectedDevelopers;
    out.developers_logic = snap.developersLogic;
  }
  if (snap.selectedAgeRatings.length > 0) {
    out.age_ratings = snap.selectedAgeRatings;
    out.age_ratings_logic = snap.ageRatingsLogic;
  }
  if (snap.selectedRegions.length > 0) {
    out.regions = snap.selectedRegions;
    out.regions_logic = snap.regionsLogic;
  }
  if (snap.selectedLanguages.length > 0) {
    out.languages = snap.selectedLanguages;
    out.languages_logic = snap.languagesLogic;
  }
  if (snap.selectedPlayerCounts.length > 0) {
    out.player_counts = snap.selectedPlayerCounts;
    out.player_counts_logic = snap.playerCountsLogic;
  }
  if (snap.selectedMetadataProviders.length > 0) {
    out.metadata_providers = snap.selectedMetadataProviders;
    out.metadata_providers_logic = snap.metadataProvidersLogic;
  }
  if (snap.selectedTags.length > 0) {
    out.tags = snap.selectedTags;
    out.tags_logic = snap.tagsLogic;
  }
  if (snap.selectedStatuses.length > 0) {
    out.selected_status = snap.selectedStatuses;
    out.statuses_logic = snap.statusesLogic;
  }

  const lengthMin = playtimeHoursToSeconds(snap.selectedLengthMinHours);
  if (lengthMin !== null) out.hltb_main_story_min = lengthMin;
  const lengthMax = playtimeHoursToSeconds(snap.selectedLengthMaxHours);
  if (lengthMax !== null) out.hltb_main_story_max = lengthMax;

  if (snap.filterMameMechanical !== null)
    out.mame_mechanical = snap.filterMameMechanical;
  if (snap.selectedMameSetTypes.length > 0) {
    out.mame_set_types = snap.selectedMameSetTypes;
    out.mame_set_types_logic = snap.mameSetTypesLogic;
  }
  if (snap.selectedMameSources.length > 0) {
    out.mame_sources = snap.selectedMameSources;
    out.mame_sources_logic = snap.mameSourcesLogic;
  }
  if (snap.selectedMameStatuses.length > 0) {
    out.mame_statuses = snap.selectedMameStatuses;
    out.mame_statuses_logic = snap.mameStatusesLogic;
  }
  if (snap.selectedMameOrientations.length > 0) {
    out.mame_orientations = snap.selectedMameOrientations;
    out.mame_orientations_logic = snap.mameOrientationsLogic;
  }
  if (snap.selectedMameDisplays.length > 0) {
    out.mame_displays = snap.selectedMameDisplays;
    out.mame_displays_logic = snap.mameDisplaysLogic;
  }
  if (snap.selectedMameControls.length > 0) {
    out.mame_controls = snap.selectedMameControls;
    out.mame_controls_logic = snap.mameControlsLogic;
  }

  return out;
}

/** True when at least one filter is set: drives the "no filters" warning. */
export function hasAnySmartFilterCriteria(c: SmartFilterCriteria): boolean {
  return Object.keys(c).length > 0;
}

/** One row of the human-readable summary. */
export interface SmartCriteriaSummaryItem {
  key: string;
  icon: string;
  label: string;
  /** Either a list of value chips or a single boolean-style label. */
  values?: string[] | undefined;
  logic?: FilterLogic | undefined;
}

// Maps each storage key to its (icon, label, kind).
//   - "list":     array of strings → values chip list
//   - "bool":     true flag → no values, label says it all
//   - "search":   single string → values = [searchTerm]
//   - "platforms": ids → values = mapper(id)
//   - "collection":      single id (number) → values = [mapper(id)]
//   - "virtual-collection": single id (string) → values = [mapper(id)]
//   - "smart-collection":   single id (number) → values = [mapper(id)]
type FieldKind =
  | "list"
  | "bool"
  | "search"
  | "platforms"
  | "collection"
  | "virtual-collection"
  | "smart-collection"
  | "playtime";
interface FieldSpec {
  storage: keyof SmartFilterCriteria;
  logicStorage?: keyof SmartFilterCriteria;
  icon: string;
  labelKey: string;
  defaultLabel: string;
  /** "bool" fields only: label shown when the stored value is `false`. */
  negLabelKey?: string;
  negDefaultLabel?: string;
  kind: FieldKind;
}

// Order = visual order of the summary. Stable across renders.
const FIELDS: FieldSpec[] = [
  {
    storage: "search_term",
    icon: "mdi-magnify",
    labelKey: "common.search",
    defaultLabel: "Search",
    kind: "search",
  },
  {
    storage: "platform_ids",
    icon: "mdi-monitor",
    labelKey: "common.platforms",
    defaultLabel: "Platforms",
    kind: "platforms",
  },
  {
    storage: "collection_id",
    icon: "mdi-bookmark-outline",
    labelKey: "platform.collection",
    defaultLabel: "Collection",
    kind: "collection",
  },
  {
    storage: "virtual_collection_id",
    icon: "mdi-bookmark-box",
    labelKey: "common.virtual-collection",
    defaultLabel: "Virtual collection",
    kind: "virtual-collection",
  },
  {
    storage: "smart_collection_id",
    icon: "mdi-bookmark-multiple-outline",
    labelKey: "common.smart-collection",
    defaultLabel: "Smart collection",
    kind: "smart-collection",
  },
  {
    storage: "favorite",
    icon: "mdi-star",
    labelKey: "platform.show-favorites",
    defaultLabel: "Favorite",
    negLabelKey: "platform.show-not-favorites-only",
    negDefaultLabel: "Show non-favorite ROMs only",
    kind: "bool",
  },
  {
    storage: "matched",
    icon: "mdi-check-decagram",
    labelKey: "platform.show-matched",
    defaultLabel: "Matched",
    negLabelKey: "platform.show-unmatched",
    negDefaultLabel: "Unmatched",
    kind: "bool",
  },
  {
    storage: "duplicate",
    icon: "mdi-content-duplicate",
    labelKey: "platform.show-duplicates",
    defaultLabel: "Has versions",
    negLabelKey: "platform.show-not-duplicates-only",
    negDefaultLabel: "Show ROMs without versions only",
    kind: "bool",
  },
  {
    storage: "playable",
    icon: "mdi-gamepad-variant-outline",
    labelKey: "platform.show-playables",
    defaultLabel: "Playable in browser",
    negLabelKey: "platform.show-not-playables-only",
    negDefaultLabel: "Show ROMs not playable in browser only",
    kind: "bool",
  },
  {
    storage: "has_ra",
    icon: "mdi-trophy-outline",
    labelKey: "platform.show-ra",
    defaultLabel: "Has RetroAchievements",
    negLabelKey: "platform.show-not-ra-only",
    negDefaultLabel: "Show ROMs without RetroAchievements only",
    kind: "bool",
  },
  {
    storage: "has_saves",
    icon: "mdi-content-save-outline",
    labelKey: "platform.has-saves",
    defaultLabel: "Has saves",
    negLabelKey: "platform.show-not-saves-only",
    negDefaultLabel: "Show ROMs without saves only",
    kind: "bool",
  },
  {
    storage: "has_states",
    icon: "mdi-camera-outline",
    labelKey: "platform.has-states",
    defaultLabel: "Has save states",
    negLabelKey: "platform.show-not-states-only",
    negDefaultLabel: "Show ROMs without save states only",
    kind: "bool",
  },
  {
    storage: "has_soundtrack",
    icon: "mdi-music-note",
    labelKey: "platform.has-soundtrack",
    defaultLabel: "Has soundtrack",
    negLabelKey: "platform.show-no-soundtrack-only",
    negDefaultLabel: "Show ROMs without soundtracks only",
    kind: "bool",
  },
  {
    storage: "missing",
    icon: "mdi-file-alert-outline",
    labelKey: "platform.show-missing",
    defaultLabel: "Missing from disk",
    negLabelKey: "platform.show-not-missing-only",
    negDefaultLabel: "Show ROMs present on disk only",
    kind: "bool",
  },
  {
    storage: "physical",
    icon: "mdi-cube-outline",
    labelKey: "platform.show-physical",
    defaultLabel: "Physical game",
    negLabelKey: "platform.show-not-physical-only",
    negDefaultLabel: "Show only ROMs with a file",
    kind: "bool",
  },
  {
    storage: "verified",
    icon: "mdi-shield-check-outline",
    labelKey: "platform.show-verified",
    defaultLabel: "Hash verified",
    negLabelKey: "platform.show-not-verified-only",
    negDefaultLabel: "Show ROMs without a hash match only",
    kind: "bool",
  },
  {
    storage: "genres",
    logicStorage: "genres_logic",
    icon: "mdi-shape-outline",
    labelKey: "platform.genre",
    defaultLabel: "Genres",
    kind: "list",
  },
  {
    storage: "franchises",
    logicStorage: "franchises_logic",
    icon: "mdi-source-branch",
    labelKey: "platform.franchise",
    defaultLabel: "Franchises",
    kind: "list",
  },
  {
    storage: "collections",
    logicStorage: "collections_logic",
    icon: "mdi-bookmark-multiple-outline",
    labelKey: "platform.collection",
    defaultLabel: "Collections",
    kind: "list",
  },
  {
    storage: "companies",
    logicStorage: "companies_logic",
    icon: "mdi-domain",
    labelKey: "platform.company",
    defaultLabel: "Companies",
    kind: "list",
  },
  {
    storage: "publishers",
    logicStorage: "publishers_logic",
    icon: "mdi-bank-outline",
    labelKey: "platform.publisher",
    defaultLabel: "Publishers",
    kind: "list",
  },
  {
    storage: "developers",
    logicStorage: "developers_logic",
    icon: "mdi-code-tags",
    labelKey: "platform.developer",
    defaultLabel: "Developers",
    kind: "list",
  },
  {
    storage: "age_ratings",
    logicStorage: "age_ratings_logic",
    icon: "mdi-account-child-outline",
    labelKey: "platform.age-rating",
    defaultLabel: "Age ratings",
    kind: "list",
  },
  {
    storage: "regions",
    logicStorage: "regions_logic",
    icon: "mdi-earth",
    labelKey: "platform.region",
    defaultLabel: "Regions",
    kind: "list",
  },
  {
    storage: "languages",
    logicStorage: "languages_logic",
    icon: "mdi-translate",
    labelKey: "platform.language",
    defaultLabel: "Languages",
    kind: "list",
  },
  {
    storage: "player_counts",
    logicStorage: "player_counts_logic",
    icon: "mdi-account-multiple-outline",
    labelKey: "platform.player-count",
    defaultLabel: "Player counts",
    kind: "list",
  },
  {
    storage: "metadata_providers",
    logicStorage: "metadata_providers_logic",
    icon: "mdi-database-outline",
    labelKey: "platform.metadata-provider",
    defaultLabel: "Metadata providers",
    kind: "list",
  },
  {
    storage: "tags",
    logicStorage: "tags_logic",
    icon: "mdi-tag-outline",
    labelKey: "platform.tag",
    defaultLabel: "Tags",
    kind: "list",
  },
  {
    storage: "selected_status",
    logicStorage: "statuses_logic",
    icon: "mdi-flag-outline",
    labelKey: "platform.status",
    defaultLabel: "Statuses",
    kind: "list",
  },
  {
    storage: "hltb_main_story_min",
    icon: "mdi-timer-outline",
    labelKey: "platform.length-at-least",
    defaultLabel: "Length at least",
    kind: "playtime",
  },
  {
    storage: "hltb_main_story_max",
    icon: "mdi-timer-outline",
    labelKey: "platform.length-at-most",
    defaultLabel: "Length at most",
    kind: "playtime",
  },
  {
    storage: "mame_mechanical",
    icon: "mdi-cog-outline",
    labelKey: "platform.show-mame-mechanical-only",
    defaultLabel: "Show mechanical machines only",
    negLabelKey: "platform.show-not-mame-mechanical-only",
    negDefaultLabel: "Hide mechanical machines",
    kind: "bool",
  },
  {
    storage: "mame_set_types",
    logicStorage: "mame_set_types_logic",
    icon: "mdi-family-tree",
    labelKey: "platform.mame-set-type",
    defaultLabel: "Set type",
    kind: "list",
  },
  {
    storage: "mame_sources",
    logicStorage: "mame_sources_logic",
    icon: "mdi-file-code-outline",
    labelKey: "platform.mame-source",
    defaultLabel: "Source driver",
    kind: "list",
  },
  {
    storage: "mame_statuses",
    logicStorage: "mame_statuses_logic",
    icon: "mdi-check-circle-outline",
    labelKey: "platform.mame-status",
    defaultLabel: "Driver status",
    kind: "list",
  },
  {
    storage: "mame_orientations",
    logicStorage: "mame_orientations_logic",
    icon: "mdi-phone-rotate-portrait",
    labelKey: "platform.mame-orientation",
    defaultLabel: "Orientation",
    kind: "list",
  },
  {
    storage: "mame_displays",
    logicStorage: "mame_displays_logic",
    icon: "mdi-monitor",
    labelKey: "platform.mame-display",
    defaultLabel: "Display",
    kind: "list",
  },
  {
    storage: "mame_controls",
    logicStorage: "mame_controls_logic",
    icon: "mdi-gamepad-variant-outline",
    labelKey: "platform.mame-controls",
    defaultLabel: "Controls",
    kind: "list",
  },
];

export interface SummaryLookups {
  /** Platform id → display name. */
  platform?: (id: number) => string | null;
  /** Regular collection id → display name. */
  collection?: (id: number) => string | null;
  /** Virtual collection id → display name. */
  virtualCollection?: (id: string) => string | null;
  /** Smart collection id → display name. */
  smartCollection?: (id: number) => string | null;
}

/**
 * Translate `filter_criteria` into a structured list of rows the UI can
 * render. Callers pass:
 *   - `t`       - vue-i18n composer for labels.
 *   - `lookups` - id → display name resolvers for platforms / collections.
 *     Each is optional; rows fall back to a `#id` chip when missing.
 *
 * The legacy `(id) => string | null` shape (platforms-only) stays
 * supported so older call sites don't break before migration.
 */
export function summarizeSmartFilterCriteria(
  criteria: SmartFilterCriteria,
  t: Composer["t"],
  lookups?: SummaryLookups | ((id: number) => string | null),
  locale?: string,
): SmartCriteriaSummaryItem[] {
  const resolved: SummaryLookups =
    typeof lookups === "function" ? { platform: lookups } : (lookups ?? {});
  const out: SmartCriteriaSummaryItem[] = [];
  for (const f of FIELDS) {
    const raw = criteria[f.storage];
    const label = t(f.labelKey, f.defaultLabel);

    if (f.kind === "search") {
      if (typeof raw === "string" && raw.length > 0) {
        out.push({ key: f.storage, icon: f.icon, label, values: [raw] });
      }
    } else if (f.kind === "bool") {
      if (raw === true) {
        out.push({ key: f.storage, icon: f.icon, label });
      } else if (raw === false) {
        out.push({
          key: f.storage,
          icon: f.icon,
          label: t(
            f.negLabelKey ?? f.labelKey,
            f.negDefaultLabel ?? f.defaultLabel,
          ),
        });
      }
    } else if (f.kind === "platforms") {
      if (Array.isArray(raw) && raw.length > 0) {
        const values = (raw as number[]).map(
          (id) => resolved.platform?.(id) ?? `#${id}`,
        );
        const logic = criteria.platforms_logic === "none" ? "none" : undefined;
        out.push({ key: f.storage, icon: f.icon, label, values, logic });
      }
    } else if (f.kind === "collection") {
      if (typeof raw === "number") {
        out.push({
          key: f.storage,
          icon: f.icon,
          label,
          values: [resolved.collection?.(raw) ?? `#${raw}`],
        });
      }
    } else if (f.kind === "virtual-collection") {
      if (typeof raw === "string" && raw.length > 0) {
        out.push({
          key: f.storage,
          icon: f.icon,
          label,
          values: [resolved.virtualCollection?.(raw) ?? raw],
        });
      }
    } else if (f.kind === "smart-collection") {
      if (typeof raw === "number") {
        out.push({
          key: f.storage,
          icon: f.icon,
          label,
          values: [resolved.smartCollection?.(raw) ?? `#${raw}`],
        });
      }
    } else if (f.kind === "playtime") {
      if (typeof raw === "number") {
        out.push({
          key: f.storage,
          icon: f.icon,
          label,
          values: [formatPlaytimeBound(raw, locale)],
        });
      }
    } else if (f.kind === "list") {
      if (Array.isArray(raw) && raw.length > 0) {
        const logic =
          f.logicStorage !== undefined
            ? (criteria[f.logicStorage] as FilterLogic | undefined)
            : undefined;
        out.push({
          key: f.storage,
          icon: f.icon,
          label,
          values: raw as string[],
          logic,
        });
      }
    }
  }
  return out;
}
