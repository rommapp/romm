import { defineStore } from "pinia";
import { romStatusMap } from "@/utils";
import type { Platform } from "./platforms";

export type FilterType =
  | "genres"
  | "franchises"
  | "collections"
  | "companies"
  | "publishers"
  | "developers"
  | "ageRatings"
  | "statuses"
  | "regions"
  | "languages"
  | "playerCounts"
  | "metadataProviders"
  | "tags"
  | "mameSetTypes"
  | "mameSources"
  | "mameStatuses"
  | "mameOrientations"
  | "mameDisplays"
  | "mameControls";

export type FilterLogicOperator = "any" | "all" | "none";
// A rom has one platform, so matching all of several is impossible.
export type PlatformFilterLogic = Exclude<FilterLogicOperator, "all">;

// Built lazily so `romStatusMap` isn't read at module-evaluation time:
// utils ↔ stores have a circular import chain (utils → navigation → router →
// roms → galleryFilter → utils) that's harmless in the app shell because
// main.ts loads router first, but trips Storybook (no router boot) with a
// TDZ error on `romStatusMap`.
const buildDefaultFilterState = () => ({
  activeFilterDrawer: false,
  searchTerm: null as string | null,
  filterPlatforms: [] as Platform[],
  filterGenres: [] as string[],
  filterFranchises: [] as string[],
  filterCollections: [] as string[],
  filterCompanies: [] as string[],
  filterPublishers: [] as string[],
  filterDevelopers: [] as string[],
  filterAgeRatings: [] as string[],
  filterRegions: [] as string[],
  filterLanguages: [] as string[],
  filterPlayerCounts: [] as string[],
  filterTags: [] as string[],
  filterMameSetTypes: [] as string[],
  filterMameSources: [] as string[],
  filterMameStatuses: [] as string[],
  filterMameOrientations: [] as string[],
  filterMameDisplays: [] as string[],
  filterMameControls: [] as string[],
  filterStatuses: Object.keys(romStatusMap),
  filterMatched: null as boolean | null, // null = all, true = matched, false = unmatched
  filterFavorites: null as boolean | null, // null = all, true = favorites, false = not favorites
  filterDuplicates: null as boolean | null, // null = all, true = duplicates, false = not duplicates
  filterPlayables: null as boolean | null, // null = all, true = playables, false = not playables
  filterRA: null as boolean | null, // null = all, true = has RA, false = no RA
  filterSaves: null as boolean | null, // null = all, true = has saves, false = no saves
  filterStates: null as boolean | null, // null = all, true = has states, false = no states
  filterSoundtrack: null as boolean | null, // null = all, true = has soundtrack, false = no soundtrack
  filterMissing: null as boolean | null, // null = all, true = missing, false = not missing
  filterPhysical: null as boolean | null, // null = all, true = physical, false = has a file
  filterVerified: null as boolean | null, // null = all, true = verified, false = not verified
  filterMameMechanical: null as boolean | null, // null = all, true = mechanical, false = not mechanical
  selectedPlatform: null as Platform | null,
  selectedPlatforms: [] as Platform[],
  selectedGenres: [] as string[],
  selectedFranchises: [] as string[],
  selectedCollections: [] as string[],
  selectedCompanies: [] as string[],
  selectedPublishers: [] as string[],
  selectedDevelopers: [] as string[],
  selectedAgeRatings: [] as string[],
  selectedRegions: [] as string[],
  selectedLanguages: [] as string[],
  selectedPlayerCounts: [] as string[],
  selectedMetadataProviders: [] as string[],
  selectedTags: [] as string[],
  selectedMameSetTypes: [] as string[],
  selectedMameSources: [] as string[],
  selectedMameStatuses: [] as string[],
  selectedMameOrientations: [] as string[],
  selectedMameDisplays: [] as string[],
  selectedMameControls: [] as string[],
  selectedStatuses: [] as string[],
  // HowLongToBeat main-story bounds in hours; null leaves that end open. Games
  // with no HowLongToBeat time are excluded whenever either bound is set.
  selectedLengthMinHours: null as number | null,
  selectedLengthMaxHours: null as number | null,
  // Logic operators for multi-select filters
  platformsLogic: "any" as PlatformFilterLogic,
  genresLogic: "any" as FilterLogicOperator,
  franchisesLogic: "any" as FilterLogicOperator,
  collectionsLogic: "any" as FilterLogicOperator,
  companiesLogic: "any" as FilterLogicOperator,
  publishersLogic: "any" as FilterLogicOperator,
  developersLogic: "any" as FilterLogicOperator,
  ageRatingsLogic: "any" as FilterLogicOperator,
  regionsLogic: "any" as FilterLogicOperator,
  languagesLogic: "any" as FilterLogicOperator,
  statusesLogic: "any" as FilterLogicOperator,
  playerCountsLogic: "any" as FilterLogicOperator,
  metadataProvidersLogic: "any" as FilterLogicOperator,
  tagsLogic: "any" as FilterLogicOperator,
  mameSetTypesLogic: "any" as FilterLogicOperator,
  mameSourcesLogic: "any" as FilterLogicOperator,
  mameStatusesLogic: "any" as FilterLogicOperator,
  mameOrientationsLogic: "any" as FilterLogicOperator,
  mameDisplaysLogic: "any" as FilterLogicOperator,
  mameControlsLogic: "any" as FilterLogicOperator,
});

export default defineStore("galleryFilter", {
  state: () => buildDefaultFilterState(),

  actions: {
    switchActiveFilterDrawer() {
      this.activeFilterDrawer = !this.activeFilterDrawer;
    },
    setFilterPlatforms(platforms: Platform[]) {
      this.filterPlatforms = platforms;
    },
    setFilterGenres(genres: string[] | null | undefined) {
      this.filterGenres = genres ?? [];
    },
    setFilterFranchises(franchises: string[] | null | undefined) {
      this.filterFranchises = franchises ?? [];
    },
    setFilterCollections(collections: string[] | null | undefined) {
      this.filterCollections = collections ?? [];
    },
    setFilterCompanies(companies: string[] | null | undefined) {
      this.filterCompanies = companies ?? [];
    },
    setFilterPublishers(publishers: string[] | null | undefined) {
      this.filterPublishers = publishers ?? [];
    },
    setFilterDevelopers(developers: string[] | null | undefined) {
      this.filterDevelopers = developers ?? [];
    },
    setFilterAgeRatings(ageRatings: string[] | null | undefined) {
      this.filterAgeRatings = ageRatings ?? [];
    },
    setFilterRegions(regions: string[] | null | undefined) {
      this.filterRegions = regions ?? [];
    },
    setFilterLanguages(languages: string[] | null | undefined) {
      this.filterLanguages = languages ?? [];
    },
    setFilterPlayerCounts(playerCounts: string[] | null | undefined) {
      this.filterPlayerCounts = playerCounts ?? [];
    },
    setFilterTags(tags: string[] | null | undefined) {
      this.filterTags = tags ?? [];
    },
    setFilterMameSetTypes(values: string[] | null | undefined) {
      this.filterMameSetTypes = values ?? [];
    },
    setFilterMameSources(values: string[] | null | undefined) {
      this.filterMameSources = values ?? [];
    },
    setFilterMameStatuses(values: string[] | null | undefined) {
      this.filterMameStatuses = values ?? [];
    },
    setFilterMameOrientations(values: string[] | null | undefined) {
      this.filterMameOrientations = values ?? [];
    },
    setFilterMameDisplays(values: string[] | null | undefined) {
      this.filterMameDisplays = values ?? [];
    },
    setFilterMameControls(values: string[] | null | undefined) {
      this.filterMameControls = values ?? [];
    },
    setSelectedFilterPlatform(platform: Platform) {
      this.selectedPlatform = platform
        ? this.filterPlatforms.find((p) => p.id === platform.id) || null
        : null;
    },
    setSelectedFilterPlatforms(platforms: Platform[]) {
      this.selectedPlatforms = platforms;
      // Clear single platform selection to avoid conflicts
      this.selectedPlatform = null;
    },
    setPlatformsLogic(logic: PlatformFilterLogic) {
      this.platformsLogic = logic;
    },
    setSelectedFilterGenres(genres: string[]) {
      this.selectedGenres = genres;
    },
    setGenresLogic(logic: FilterLogicOperator) {
      this.genresLogic = logic;
    },
    setSelectedFilterFranchises(franchises: string[]) {
      this.selectedFranchises = franchises;
    },
    setFranchisesLogic(logic: FilterLogicOperator) {
      this.franchisesLogic = logic;
    },
    setSelectedFilterCollections(collections: string[]) {
      this.selectedCollections = collections;
    },
    setCollectionsLogic(logic: FilterLogicOperator) {
      this.collectionsLogic = logic;
    },
    setSelectedFilterCompanies(companies: string[]) {
      this.selectedCompanies = companies;
    },
    setCompaniesLogic(logic: FilterLogicOperator) {
      this.companiesLogic = logic;
    },
    setSelectedFilterPublishers(publishers: string[]) {
      this.selectedPublishers = publishers;
    },
    setPublishersLogic(logic: FilterLogicOperator) {
      this.publishersLogic = logic;
    },
    setSelectedFilterDevelopers(developers: string[]) {
      this.selectedDevelopers = developers;
    },
    setDevelopersLogic(logic: FilterLogicOperator) {
      this.developersLogic = logic;
    },
    setSelectedFilterAgeRatings(ageRatings: string[]) {
      this.selectedAgeRatings = ageRatings;
    },
    setAgeRatingsLogic(logic: FilterLogicOperator) {
      this.ageRatingsLogic = logic;
    },
    setSelectedFilterRegions(regions: string[]) {
      this.selectedRegions = regions;
    },
    setRegionsLogic(logic: FilterLogicOperator) {
      this.regionsLogic = logic;
    },
    setSelectedFilterLanguages(languages: string[]) {
      this.selectedLanguages = languages;
    },
    setLanguagesLogic(logic: FilterLogicOperator) {
      this.languagesLogic = logic;
    },
    setSelectedFilterPlayerCounts(playerCounts: string[]) {
      this.selectedPlayerCounts = playerCounts;
    },
    setPlayerCountsLogic(logic: FilterLogicOperator) {
      this.playerCountsLogic = logic;
    },
    setSelectedFilterMetadataProviders(metadataProviders: string[]) {
      this.selectedMetadataProviders = metadataProviders;
    },
    setMetadataProvidersLogic(logic: FilterLogicOperator) {
      this.metadataProvidersLogic = logic;
    },
    setSelectedFilterTags(tags: string[]) {
      this.selectedTags = tags;
    },
    setTagsLogic(logic: FilterLogicOperator) {
      this.tagsLogic = logic;
    },
    setSelectedFilterMameSetTypes(values: string[]) {
      this.selectedMameSetTypes = values;
    },
    setMameSetTypesLogic(logic: FilterLogicOperator) {
      this.mameSetTypesLogic = logic;
    },
    setSelectedFilterMameSources(values: string[]) {
      this.selectedMameSources = values;
    },
    setMameSourcesLogic(logic: FilterLogicOperator) {
      this.mameSourcesLogic = logic;
    },
    setSelectedFilterMameStatuses(values: string[]) {
      this.selectedMameStatuses = values;
    },
    setMameStatusesLogic(logic: FilterLogicOperator) {
      this.mameStatusesLogic = logic;
    },
    setSelectedFilterMameOrientations(values: string[]) {
      this.selectedMameOrientations = values;
    },
    setMameOrientationsLogic(logic: FilterLogicOperator) {
      this.mameOrientationsLogic = logic;
    },
    setSelectedFilterMameDisplays(values: string[]) {
      this.selectedMameDisplays = values;
    },
    setMameDisplaysLogic(logic: FilterLogicOperator) {
      this.mameDisplaysLogic = logic;
    },
    setSelectedFilterMameControls(values: string[]) {
      this.selectedMameControls = values;
    },
    setMameControlsLogic(logic: FilterLogicOperator) {
      this.mameControlsLogic = logic;
    },
    setFilterMameMechanical(value: boolean | null) {
      this.filterMameMechanical = value;
    },
    setSelectedFilterStatuses(statuses: string[]) {
      this.selectedStatuses = statuses;
    },
    setStatusesLogic(logic: FilterLogicOperator) {
      this.statusesLogic = logic;
    },
    setSelectedFilterLengthHours(min: number | null, max: number | null) {
      this.selectedLengthMinHours = min;
      this.selectedLengthMaxHours = max;
    },
    setFilterMatched(value: boolean | null) {
      this.filterMatched = value;
    },
    setFilterMatchedState(state: "all" | "matched" | "unmatched") {
      switch (state) {
        case "matched":
          this.filterMatched = true;
          break;
        case "unmatched":
          this.filterMatched = false;
          break;
        default: // "all"
          this.filterMatched = null;
          break;
      }
    },
    switchFilterMatched() {
      if (this.filterMatched === null) {
        this.filterMatched = true;
      } else if (this.filterMatched === true) {
        this.filterMatched = false;
      } else {
        this.filterMatched = null;
      }
    },
    setFilterFavorites(value: boolean | null) {
      this.filterFavorites = value;
    },
    setFilterFavoritesState(state: "all" | "favorites" | "not-favorites") {
      switch (state) {
        case "favorites":
          this.filterFavorites = true;
          break;
        case "not-favorites":
          this.filterFavorites = false;
          break;
        default: // "all"
          this.filterFavorites = null;
          break;
      }
    },
    switchFilterFavorites() {
      if (this.filterFavorites === null) {
        this.filterFavorites = true;
      } else if (this.filterFavorites === true) {
        this.filterFavorites = false;
      } else {
        this.filterFavorites = null;
      }
    },
    setFilterDuplicates(value: boolean | null) {
      this.filterDuplicates = value;
    },
    setFilterDuplicatesState(state: "all" | "duplicates" | "not-duplicates") {
      switch (state) {
        case "duplicates":
          this.filterDuplicates = true;
          break;
        case "not-duplicates":
          this.filterDuplicates = false;
          break;
        default: // "all"
          this.filterDuplicates = null;
          break;
      }
    },
    switchFilterDuplicates() {
      if (this.filterDuplicates === null) {
        this.filterDuplicates = true;
      } else if (this.filterDuplicates === true) {
        this.filterDuplicates = false;
      } else {
        this.filterDuplicates = null;
      }
    },
    setFilterPlayables(value: boolean | null) {
      this.filterPlayables = value;
    },
    setFilterPlayablesState(state: "all" | "playables" | "not-playables") {
      switch (state) {
        case "playables":
          this.filterPlayables = true;
          break;
        case "not-playables":
          this.filterPlayables = false;
          break;
        default: // "all"
          this.filterPlayables = null;
          break;
      }
    },
    switchFilterPlayables() {
      if (this.filterPlayables === null) {
        this.filterPlayables = true;
      } else if (this.filterPlayables === true) {
        this.filterPlayables = false;
      } else {
        this.filterPlayables = null;
      }
    },
    setFilterRA(value: boolean | null) {
      this.filterRA = value;
    },
    setFilterRAState(state: "all" | "has-ra" | "no-ra") {
      switch (state) {
        case "has-ra":
          this.filterRA = true;
          break;
        case "no-ra":
          this.filterRA = false;
          break;
        default: // "all"
          this.filterRA = null;
          break;
      }
    },
    switchFilterRA() {
      if (this.filterRA === null) {
        this.filterRA = true;
      } else if (this.filterRA === true) {
        this.filterRA = false;
      } else {
        this.filterRA = null;
      }
    },
    setFilterSaves(value: boolean | null) {
      this.filterSaves = value;
    },
    setFilterSavesState(state: "all" | "has-saves" | "no-saves") {
      switch (state) {
        case "has-saves":
          this.filterSaves = true;
          break;
        case "no-saves":
          this.filterSaves = false;
          break;
        default: // "all"
          this.filterSaves = null;
          break;
      }
    },
    switchFilterSaves() {
      if (this.filterSaves === null) {
        this.filterSaves = true;
      } else if (this.filterSaves === true) {
        this.filterSaves = false;
      } else {
        this.filterSaves = null;
      }
    },
    setFilterStates(value: boolean | null) {
      this.filterStates = value;
    },
    setFilterSoundtrack(value: boolean | null) {
      this.filterSoundtrack = value;
    },
    setFilterStatesState(state: "all" | "has-states" | "no-states") {
      switch (state) {
        case "has-states":
          this.filterStates = true;
          break;
        case "no-states":
          this.filterStates = false;
          break;
        default: // "all"
          this.filterStates = null;
          break;
      }
    },
    switchFilterStates() {
      if (this.filterStates === null) {
        this.filterStates = true;
      } else if (this.filterStates === true) {
        this.filterStates = false;
      } else {
        this.filterStates = null;
      }
    },
    setFilterMissing(value: boolean | null) {
      this.filterMissing = value;
    },
    setFilterMissingState(state: "all" | "missing" | "not-missing") {
      switch (state) {
        case "missing":
          this.filterMissing = true;
          break;
        case "not-missing":
          this.filterMissing = false;
          break;
        default: // "all"
          this.filterMissing = null;
          break;
      }
    },
    switchFilterMissing() {
      if (this.filterMissing === null) {
        this.filterMissing = true;
      } else if (this.filterMissing === true) {
        this.filterMissing = false;
      } else {
        this.filterMissing = null;
      }
    },
    setFilterVerified(value: boolean | null) {
      this.filterVerified = value;
    },
    setFilterVerifiedState(state: "all" | "verified" | "not-verified") {
      switch (state) {
        case "verified":
          this.filterVerified = true;
          break;
        case "not-verified":
          this.filterVerified = false;
          break;
        default: // "all"
          this.filterVerified = null;
          break;
      }
    },
    switchFilterVerified() {
      if (this.filterVerified === null) {
        this.filterVerified = true;
      } else if (this.filterVerified === true) {
        this.filterVerified = false;
      } else {
        this.filterVerified = null;
      }
    },
    isFiltered() {
      return Boolean(
        this.filterMatched !== null ||
        this.filterFavorites !== null ||
        this.filterDuplicates !== null ||
        this.filterPlayables !== null ||
        this.filterRA !== null ||
        this.filterSaves !== null ||
        this.filterStates !== null ||
        this.filterSoundtrack !== null ||
        this.filterMissing !== null ||
        this.filterPhysical !== null ||
        this.filterVerified !== null ||
        this.filterMameMechanical !== null ||
        this.selectedPlatform ||
        this.selectedPlatforms.length > 0 ||
        this.selectedGenres.length > 0 ||
        this.selectedFranchises.length > 0 ||
        this.selectedCollections.length > 0 ||
        this.selectedCompanies.length > 0 ||
        this.selectedPublishers.length > 0 ||
        this.selectedDevelopers.length > 0 ||
        this.selectedAgeRatings.length > 0 ||
        this.selectedRegions.length > 0 ||
        this.selectedLanguages.length > 0 ||
        this.selectedPlayerCounts.length > 0 ||
        this.selectedMetadataProviders.length > 0 ||
        this.selectedTags.length > 0 ||
        this.selectedMameSetTypes.length > 0 ||
        this.selectedMameSources.length > 0 ||
        this.selectedMameStatuses.length > 0 ||
        this.selectedMameOrientations.length > 0 ||
        this.selectedMameDisplays.length > 0 ||
        this.selectedMameControls.length > 0 ||
        this.selectedStatuses.length > 0 ||
        this.selectedLengthMinHours !== null ||
        this.selectedLengthMaxHours !== null,
      );
    },
    reset() {
      Object.assign(this, buildDefaultFilterState());
    },
    resetFilters() {
      this.selectedPlatform = null;
      this.selectedPlatforms = [];
      this.selectedGenres = [];
      this.selectedFranchises = [];
      this.selectedCollections = [];
      this.selectedCompanies = [];
      this.selectedPublishers = [];
      this.selectedDevelopers = [];
      this.selectedAgeRatings = [];
      this.selectedRegions = [];
      this.selectedLanguages = [];
      this.selectedPlayerCounts = [];
      this.selectedMetadataProviders = [];
      this.selectedTags = [];
      this.selectedMameSetTypes = [];
      this.selectedMameSources = [];
      this.selectedMameStatuses = [];
      this.selectedMameOrientations = [];
      this.selectedMameDisplays = [];
      this.selectedMameControls = [];
      this.selectedStatuses = [];
      this.selectedLengthMinHours = null;
      this.selectedLengthMaxHours = null;
      this.filterMatched = null;
      this.filterFavorites = null;
      this.filterDuplicates = null;
      this.filterPlayables = null;
      this.filterRA = null;
      this.filterSaves = null;
      this.filterStates = null;
      this.filterSoundtrack = null;
      this.filterMissing = null;
      this.filterPhysical = null;
      this.filterVerified = null;
      this.filterMameMechanical = null;
      // Reset logic operators to default
      this.platformsLogic = "any";
      this.genresLogic = "any";
      this.franchisesLogic = "any";
      this.collectionsLogic = "any";
      this.companiesLogic = "any";
      this.publishersLogic = "any";
      this.developersLogic = "any";
      this.ageRatingsLogic = "any";
      this.regionsLogic = "any";
      this.languagesLogic = "any";
      this.statusesLogic = "any";
      this.playerCountsLogic = "any";
      this.metadataProvidersLogic = "any";
      this.tagsLogic = "any";
      this.mameSetTypesLogic = "any";
      this.mameSourcesLogic = "any";
      this.mameStatusesLogic = "any";
      this.mameOrientationsLogic = "any";
      this.mameDisplaysLogic = "any";
      this.mameControlsLogic = "any";
    },
  },
});
