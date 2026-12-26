import type { AxiosProgressEvent } from "axios";
import Bowser from "bowser";
import type {
  Body_delete_roms_api_roms_delete_post as DeleteRomsInput,
  Body_update_rom_api_roms__id__put as UpdateRomInput,
  BulkOperationResponse,
  DetailedRomSchema,
  LockableField,
  ManualMetadata,
  MetadataMediaType,
  PhysicalRomCreateForm,
  RecommendedRomSchema,
  RomLocksScope,
  RomLocksSummary,
  RomLocksUpdate,
  RomUserData,
  RomUserSchema,
  RomFileUserSchema,
  SearchRomSchema,
  SimilarRomSchema,
  SimpleRomSchema,
  SoundtrackTrackMetaSchema,
  UploadTargetPayload,
  UserNoteSchema,
  RomFiltersDict,
} from "@/__generated__";
import { type CustomLimitOffsetPage_SimpleRomSchema_ as GetRomsResponse } from "@/__generated__/models/CustomLimitOffsetPage_SimpleRomSchema_";
import api from "@/services/api";
import socket from "@/services/socket";
import type { PlatformFilterLogic } from "@/stores/galleryFilter";
import storeUpload from "@/stores/upload";
import { getDownloadPath } from "@/utils/downloadPath";
import { buildFormInput, type FormInputField } from "@/utils/formData";
import { newYearUtcOffsetMinutes } from "@/utils/time";
import { toError } from "@/utils/toError";

export const romApi = api;
type DetailedRom = DetailedRomSchema;
type SimpleRom = SimpleRomSchema;
type SearchRom = SearchRomSchema;

const DOWNLOAD_CLEANUP_DELAY = 100;
const UPLOAD_CHUNK_SIZE = 10 * 1024 * 1024; // 10MB per chunk
const MAX_CHUNK_RETRIES = 3;

const browser = Bowser.getParser(window.navigator.userAgent);
const engineName = browser.getEngineName();
const trackChunkUploadProgress = engineName !== "WebKit";

async function uploadRomChunked({
  platformId,
  file,
  romId,
  folder,
  overwrite = false,
}: {
  platformId: number;
  file: File;
  /** Upload into this ROM's folder instead of the platform folder. */
  romId?: number | undefined;
  /** Subfolder inside the ROM folder; empty or omitted for the root. */
  folder?: string | undefined;
  /** Replace a file of the same name in the ROM folder. */
  overwrite?: boolean | undefined;
}): Promise<void> {
  const uploadStore = storeUpload();
  const totalChunks = Math.ceil(file.size / UPLOAD_CHUNK_SIZE);

  // The header cannot carry characters outside Latin-1, so it gets the
  // percent-encoded name and the body the real one.
  const target: UploadTargetPayload = {
    filename: file.name,
    ...(romId !== undefined && {
      rom_id: romId,
      ...(folder && { folder }),
      ...(overwrite && { overwrite }),
    }),
  };
  const { data: startData } = await api.post("/roms/upload/start", target, {
    headers: {
      "X-Upload-Platform": platformId.toString(),
      "X-Upload-Filename": encodeURIComponent(file.name),
      "X-Upload-Total-Size": file.size.toString(),
      "X-Upload-Total-Chunks": totalChunks.toString(),
    },
  });
  const { upload_id } = startData;

  // An empty file sends no chunks, so no chunk ever reports it done.
  if (totalChunks === 0) uploadStore.updateChunkProgress(file.name, 100, 0);

  for (let i = 0; i < totalChunks; i++) {
    const start = i * UPLOAD_CHUNK_SIZE;
    const chunk = file.slice(
      start,
      Math.min(start + UPLOAD_CHUNK_SIZE, file.size),
    );
    let lastError: Error | null = null;

    for (let attempt = 0; attempt < MAX_CHUNK_RETRIES; attempt++) {
      try {
        await api.put(`/roms/upload/${upload_id}`, chunk, {
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Chunk-Index": i.toString(),
          },
          timeout: 120000,
          ...(trackChunkUploadProgress && {
            onUploadProgress: (progressEvent: AxiosProgressEvent) => {
              const chunkFraction = progressEvent.progress ?? 0;
              const overall = ((i + chunkFraction) / totalChunks) * 100;
              uploadStore.updateChunkProgress(
                file.name,
                overall,
                file.size,
                progressEvent.rate,
              );
            },
          }),
        });
        if (!trackChunkUploadProgress) {
          uploadStore.updateChunkProgress(
            file.name,
            ((i + 1) / totalChunks) * 100,
            file.size,
          );
        }
        lastError = null;
        break;
      } catch (err) {
        lastError = err as Error;
        if (attempt < MAX_CHUNK_RETRIES - 1) {
          await new Promise((r) => setTimeout(r, 1000 * Math.pow(2, attempt)));
        }
      }
    }

    if (lastError) {
      await api.post(`/roms/upload/${upload_id}/cancel`).catch(() => {});
      throw lastError;
    }
  }

  await api.post(`/roms/upload/${upload_id}/complete`, null, {
    timeout: 600000, // 10 minutes
  });
}

async function uploadRoms({
  platformId,
  filesToUpload,
  romId,
  folder,
  overwrite,
}: {
  platformId: number;
  filesToUpload: File[];
  romId?: number;
  folder?: string;
  overwrite?: boolean;
}) {
  if (!socket.connected) socket.connect();
  const uploadStore = storeUpload();

  const promises = filesToUpload.map((file) => {
    uploadStore.start(file.name);

    return uploadRomChunked({ platformId, file, romId, folder, overwrite })
      .then(() => null as null)
      .catch((error) => {
        uploadStore.fail(
          file.name,
          error.response?.data?.detail ?? error.message,
        );
        return Promise.reject(toError(error));
      });
  });

  return Promise.allSettled(promises);
}

export interface GetRomsParams {
  platformIds?: number[] | null;
  collectionId?: number | null;
  virtualCollectionId?: string | null;
  smartCollectionId?: number | null;
  searchTerm?: string | null;
  limit?: number;
  offset?: number;
  orderBy?: string | null;
  orderDir?: string | null;
  filterMatched?: boolean | null;
  filterFavorites?: boolean | null;
  filterDuplicates?: boolean | null;
  filterPlayables?: boolean | null;
  filterRA?: boolean | null;
  filterSaves?: boolean | null;
  filterStates?: boolean | null;
  filterSoundtrack?: boolean | null;
  filterMissing?: boolean | null;
  filterPhysical?: boolean | null;
  filterOwnedOnSteam?: boolean | null;
  filterVerified?: boolean | null;
  groupByMetaId?: boolean;
  // Multi-value filters
  selectedGenres?: string[] | null;
  selectedFranchises?: string[] | null;
  selectedCollections?: string[] | null;
  selectedCompanies?: string[] | null;
  selectedPublishers?: string[] | null;
  selectedDevelopers?: string[] | null;
  selectedAgeRatings?: string[] | null;
  selectedRegions?: string[] | null;
  selectedLanguages?: string[] | null;
  selectedPlayerCounts?: string[] | null;
  selectedMetadataProviders?: string[] | null;
  selectedTags?: string[] | null;
  selectedReleaseTypes?: string[] | null;
  selectedStatuses?: string[] | null;
  // HowLongToBeat main-story bounds, in seconds (the unit the backend stores).
  hltbMainStoryMin?: number | null;
  hltbMainStoryMax?: number | null;
  releaseYearMin?: number | null;
  releaseYearMax?: number | null;
  averageRatingMin?: number | null;
  averageRatingMax?: number | null;
  fsSizeBytesMin?: number | null;
  fsSizeBytesMax?: number | null;
  // Logic operators for multi-value filters
  platformsLogic?: PlatformFilterLogic | null;
  genresLogic?: string | null;
  franchisesLogic?: string | null;
  collectionsLogic?: string | null;
  companiesLogic?: string | null;
  publishersLogic?: string | null;
  developersLogic?: string | null;
  ageRatingsLogic?: string | null;
  regionsLogic?: string | null;
  languagesLogic?: string | null;
  statusesLogic?: string | null;
  playerCountsLogic?: string | null;
  metadataProvidersLogic?: string | null;
  tagsLogic?: string | null;
  releaseTypesLogic?: string | null;
  /** Days of the year the rom released on, as "M-D". Matches any year. */
  releasedDays?: string[] | null;
  /** Exclusive upper bound on the years `releasedDays` matches. */
  releasedBeforeYear?: number | null;
  withCharIndex?: boolean;
  withRomIdIndex?: boolean;
  withTotal?: boolean;
  /** Load exactly these roms, in this order; the backend skips the filtered
   * query, the sidecars and the total. */
  romIds?: number[] | null;
  // Cancel an in-flight request
  signal?: AbortSignal;
}

/** The `/roms` query string for `params`, shared with the cached client. */
export function buildGetRomsQuery({
  platformIds = null,
  platformsLogic = null,
  collectionId = null,
  virtualCollectionId = null,
  smartCollectionId = null,
  searchTerm = null,
  limit = 72,
  offset = 0,
  orderBy = "",
  orderDir = "asc",
  filterMatched = null,
  filterFavorites = null,
  filterDuplicates = null,
  filterPlayables = null,
  filterRA = null,
  filterSaves = null,
  filterStates = null,
  filterSoundtrack = null,
  filterMissing = null,
  filterPhysical = null,
  filterOwnedOnSteam = null,
  filterVerified = null,
  groupByMetaId = false,
  selectedGenres = null,
  selectedFranchises = null,
  selectedCollections = null,
  selectedCompanies = null,
  selectedPublishers = null,
  selectedDevelopers = null,
  selectedAgeRatings = null,
  selectedRegions = null,
  selectedLanguages = null,
  selectedPlayerCounts = null,
  selectedMetadataProviders = null,
  selectedTags = null,
  selectedReleaseTypes = null,
  selectedStatuses = null,
  hltbMainStoryMin = null,
  hltbMainStoryMax = null,
  releaseYearMin = null,
  releaseYearMax = null,
  averageRatingMin = null,
  averageRatingMax = null,
  fsSizeBytesMin = null,
  fsSizeBytesMax = null,
  // Logic operators
  genresLogic = null,
  franchisesLogic = null,
  collectionsLogic = null,
  companiesLogic = null,
  publishersLogic = null,
  developersLogic = null,
  ageRatingsLogic = null,
  regionsLogic = null,
  languagesLogic = null,
  statusesLogic = null,
  playerCountsLogic = null,
  metadataProvidersLogic = null,
  tagsLogic = null,
  releaseTypesLogic = null,
  releasedDays = null,
  releasedBeforeYear = null,
  withCharIndex = undefined,
  withRomIdIndex = undefined,
  withTotal = undefined,
  romIds = null,
}: Omit<GetRomsParams, "signal">) {
  return {
    platform_ids:
      platformIds && platformIds.length > 0 ? platformIds : undefined,
    platforms_logic:
      platformIds && platformIds.length > 0 && platformsLogic === "none"
        ? platformsLogic
        : undefined,
    collection_id: collectionId,
    virtual_collection_id: virtualCollectionId,
    smart_collection_id: smartCollectionId,
    search_term: searchTerm,
    limit: limit,
    offset: offset,
    order_by: orderBy,
    order_dir: orderDir,
    group_by_meta_id: groupByMetaId,
    genres:
      selectedGenres && selectedGenres.length > 0 ? selectedGenres : undefined,
    franchises:
      selectedFranchises && selectedFranchises.length > 0
        ? selectedFranchises
        : undefined,
    collections:
      selectedCollections && selectedCollections.length > 0
        ? selectedCollections
        : undefined,
    companies:
      selectedCompanies && selectedCompanies.length > 0
        ? selectedCompanies
        : undefined,
    publishers:
      selectedPublishers && selectedPublishers.length > 0
        ? selectedPublishers
        : undefined,
    developers:
      selectedDevelopers && selectedDevelopers.length > 0
        ? selectedDevelopers
        : undefined,
    age_ratings:
      selectedAgeRatings && selectedAgeRatings.length > 0
        ? selectedAgeRatings
        : undefined,
    statuses:
      selectedStatuses && selectedStatuses.length > 0
        ? selectedStatuses
        : undefined,
    regions:
      selectedRegions && selectedRegions.length > 0
        ? selectedRegions
        : undefined,
    languages:
      selectedLanguages && selectedLanguages.length > 0
        ? selectedLanguages
        : undefined,
    player_counts:
      selectedPlayerCounts && selectedPlayerCounts.length > 0
        ? selectedPlayerCounts
        : undefined,
    metadata_providers:
      selectedMetadataProviders && selectedMetadataProviders.length > 0
        ? selectedMetadataProviders
        : undefined,
    tags: selectedTags && selectedTags.length > 0 ? selectedTags : undefined,
    release_types:
      selectedReleaseTypes && selectedReleaseTypes.length > 0
        ? selectedReleaseTypes
        : undefined,
    // Logic operators
    genres_logic:
      selectedGenres && selectedGenres.length > 0
        ? genresLogic || "any"
        : undefined,
    franchises_logic:
      selectedFranchises && selectedFranchises.length > 0
        ? franchisesLogic || "any"
        : undefined,
    collections_logic:
      selectedCollections && selectedCollections.length > 0
        ? collectionsLogic || "any"
        : undefined,
    companies_logic:
      selectedCompanies && selectedCompanies.length > 0
        ? companiesLogic || "any"
        : undefined,
    publishers_logic:
      selectedPublishers && selectedPublishers.length > 0
        ? publishersLogic || "any"
        : undefined,
    developers_logic:
      selectedDevelopers && selectedDevelopers.length > 0
        ? developersLogic || "any"
        : undefined,
    age_ratings_logic:
      selectedAgeRatings && selectedAgeRatings.length > 0
        ? ageRatingsLogic || "any"
        : undefined,
    regions_logic:
      selectedRegions && selectedRegions.length > 0
        ? regionsLogic || "any"
        : undefined,
    languages_logic:
      selectedLanguages && selectedLanguages.length > 0
        ? languagesLogic || "any"
        : undefined,
    statuses_logic:
      selectedStatuses && selectedStatuses.length > 0
        ? statusesLogic || "any"
        : undefined,
    player_counts_logic:
      selectedPlayerCounts && selectedPlayerCounts.length > 0
        ? playerCountsLogic || "any"
        : undefined,
    metadata_providers_logic:
      selectedMetadataProviders && selectedMetadataProviders.length > 0
        ? metadataProvidersLogic || "any"
        : undefined,
    tags_logic:
      selectedTags && selectedTags.length > 0 ? tagsLogic || "any" : undefined,
    release_types_logic:
      selectedReleaseTypes && selectedReleaseTypes.length > 0
        ? releaseTypesLogic || "any"
        : undefined,
    ...(hltbMainStoryMin !== null
      ? { hltb_main_story_min: hltbMainStoryMin }
      : {}),
    ...(hltbMainStoryMax !== null
      ? { hltb_main_story_max: hltbMainStoryMax }
      : {}),
    ...(releaseYearMin !== null ? { release_year_min: releaseYearMin } : {}),
    ...(releaseYearMax !== null ? { release_year_max: releaseYearMax } : {}),
    ...(averageRatingMin !== null
      ? { average_rating_min: averageRatingMin }
      : {}),
    ...(averageRatingMax !== null
      ? { average_rating_max: averageRatingMax }
      : {}),
    ...(fsSizeBytesMin !== null ? { fs_size_bytes_min: fsSizeBytesMin } : {}),
    ...(fsSizeBytesMax !== null ? { fs_size_bytes_max: fsSizeBytesMax } : {}),
    ...(filterMatched !== null ? { matched: filterMatched } : {}),
    ...(filterFavorites !== null ? { favorite: filterFavorites } : {}),
    ...(filterDuplicates !== null ? { duplicate: filterDuplicates } : {}),
    ...(filterPlayables !== null ? { playable: filterPlayables } : {}),
    ...(filterMissing !== null ? { missing: filterMissing } : {}),
    ...(filterPhysical !== null ? { physical: filterPhysical } : {}),
    ...(filterOwnedOnSteam !== null
      ? { owned_on_steam: filterOwnedOnSteam }
      : {}),
    ...(filterRA !== null ? { has_ra: filterRA } : {}),
    ...(filterSaves !== null ? { has_saves: filterSaves } : {}),
    ...(filterStates !== null ? { has_states: filterStates } : {}),
    ...(filterSoundtrack !== null ? { has_soundtrack: filterSoundtrack } : {}),
    ...(filterVerified !== null ? { verified: filterVerified } : {}),
    released_days:
      releasedDays && releasedDays.length > 0 ? releasedDays : undefined,
    // Only meaningful alongside the days it bounds.
    released_before_year:
      releasedDays && releasedDays.length > 0 ? releasedBeforeYear : undefined,
    ...(withCharIndex !== undefined ? { with_char_index: withCharIndex } : {}),
    // Date sorts split their groups into years where this browser's year ends.
    ...(withCharIndex !== false && newYearUtcOffsetMinutes() !== 0
      ? { utc_offset: newYearUtcOffsetMinutes() }
      : {}),
    ...(withRomIdIndex !== undefined
      ? { with_rom_id_index: withRomIdIndex }
      : {}),
    ...(withTotal !== undefined ? { with_total: withTotal } : {}),
    rom_ids: romIds && romIds.length > 0 ? romIds : undefined,
  };
}

async function getRoms({ signal, ...params }: GetRomsParams) {
  return api.get<GetRomsResponse>(`/roms`, {
    params: buildGetRomsQuery(params),
    ...(signal ? { signal } : {}),
  });
}

export const RECENT_ROMS_LIMIT = 15;
export const RECENT_PLAYED_ROMS_LIMIT = 15;

async function getRecentRoms() {
  return api.get<GetRomsResponse>("/roms", {
    params: {
      order_by: "id",
      order_dir: "desc",
      limit: RECENT_ROMS_LIMIT,
      with_char_index: false,
      with_rom_id_index: false,
      with_total: false,
    },
  });
}

async function getRecentPlayedRoms() {
  return api.get<GetRomsResponse>("/roms", {
    params: {
      order_by: "last_played",
      order_dir: "desc",
      limit: RECENT_PLAYED_ROMS_LIMIT,
      with_char_index: false,
      with_rom_id_index: false,
      with_total: false,
      last_played: true,
    },
  });
}

/** The roms matched to these RetroAchievements game IDs, in that order. */
async function getRomsByRaIds(raIds: number[]) {
  return api.get<GetRomsResponse>("/roms", { params: { ra_ids: raIds } });
}

// IGDB's similar games list contains up to 10 entries.
export const SIMILAR_ROMS_LIMIT = 10;
export const RECOMMENDED_ROMS_LIMIT = 15;

/** Library games similar to this one, from the precomputed similarity index. */
async function getSimilarRoms({
  romId,
  limit = SIMILAR_ROMS_LIMIT,
  ...config
}: {
  romId: number;
  limit?: number;
  signal?: AbortSignal;
}) {
  return api.get<SimilarRomSchema[]>(`/roms/${romId}/similar`, {
    params: { limit },
    ...config,
  });
}

/** Personalised recommendations for the signed-in user. */
async function getRecommendedRoms({
  limit = RECOMMENDED_ROMS_LIMIT,
  refresh = false,
  ...config
}: {
  limit?: number;
  refresh?: boolean;
  signal?: AbortSignal;
} = {}) {
  return api.get<RecommendedRomSchema[]>("/recommendations", {
    params: { limit, ...(refresh ? { refresh: true } : {}) },
    ...config,
  });
}

async function getRom({
  romId,
  ...config
}: {
  romId: number;
  signal?: AbortSignal;
}) {
  return api.get<DetailedRom>(`/roms/${romId}`, config);
}

async function getRomSimple({
  romId,
  ...config
}: {
  romId: number;
  signal?: AbortSignal;
}) {
  // `/roms/{id}/simple`: returns `SimpleRomSchema` with no eager-loaded
  // notes / saves / states / screenshots / collections arrays. Designed
  // for the v2 gallery card's per-card fetch path. Detail-level data is
  // pulled on demand (game details page, quick-note dialog open).
  return api.get<SimpleRom>(`/roms/${romId}/simple`, config);
}

async function getRandomRom({
  platformIds = null,
  collectionId = null,
  virtualCollectionId = null,
  smartCollectionId = null,
}: {
  platformIds?: number[] | null;
  collectionId?: number | null;
  virtualCollectionId?: string | null;
  smartCollectionId?: number | null;
} = {}) {
  return api.get<SimpleRom | null>("/roms/random", {
    params: {
      platform_ids:
        platformIds && platformIds.length > 0 ? platformIds : undefined,
      collection_id: collectionId,
      virtual_collection_id: virtualCollectionId,
      smart_collection_id: smartCollectionId,
    },
  });
}

async function getRomByMetadataProvider({
  field,
  id,
}: {
  field: Partial<keyof DetailedRom>;
  id: number;
}) {
  return api.get<DetailedRom>(`/roms/by-metadata-provider/`, {
    params: { [field]: id },
  });
}

async function searchRom({
  romId,
  searchTerm,
  searchBy,
}: {
  romId: number;
  searchTerm: string;
  searchBy: string;
}) {
  return api.get<SearchRom[]>("/search/roms", {
    params: {
      rom_id: romId,
      search_term: searchTerm,
      search_by: searchBy,
    },
  });
}

async function createPhysicalRom({
  platformId,
  name,
  upc,
}: {
  platformId: number;
  name?: string | undefined;
  upc?: string | undefined;
}) {
  const payload: PhysicalRomCreateForm = {
    platform_id: platformId,
    name: name || null,
    upc: upc || null,
  };
  return api.post<DetailedRom>("/roms/physical", payload);
}

function triggerFileDownload(href: string) {
  return new Promise<void>((resolve) => {
    const a = document.createElement("a");
    a.href = href;
    a.style.display = "none";

    document.body.appendChild(a);
    a.click();

    setTimeout(() => {
      document.body.removeChild(a);
      resolve();
    }, DOWNLOAD_CLEANUP_DELAY);
  });
}

async function downloadRom({
  rom,
  fileIDs = [],
  format,
}: {
  rom: SimpleRom;
  fileIDs?: number[];
  format?: string;
}) {
  return triggerFileDownload(getDownloadPath({ rom, fileIDs, format }));
}

/** Ask for one byte of a `?format=` download, which starts its conversion.
 *  206/200 once it can be served, 202 while it converts, 406 when it can't be. */
async function probeFormatDownload(href: string) {
  const response = await api.get(href, {
    // `href` is a full `/api` path.
    baseURL: "",
    headers: { Range: "bytes=0-0" },
    responseType: "blob",
    validateStatus: (status) => status < 500,
  });
  const retryAfter = Number(response.headers["retry-after"]);
  return {
    status: response.status,
    retryAfterSeconds:
      Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
  };
}

// A platform/collection selector is expanded server-side into the full ROM
// list, keeping the URL short (an explicit `romIDs` list can overflow the
// browser's URL length limit for large libraries). Pass exactly one selector;
// `romIDs` stays the fallback for ad-hoc multi-selections.
async function bulkDownloadRoms({
  romIDs,
  platformId,
  collectionId,
  virtualCollectionId,
  smartCollectionId,
  filename,
}: {
  romIDs?: number[] | undefined;
  platformId?: number | undefined;
  collectionId?: number | undefined;
  virtualCollectionId?: string | undefined;
  smartCollectionId?: number | undefined;
  filename?: string | undefined;
}) {
  const queryParams = new URLSearchParams();
  if (platformId != null) {
    queryParams.append("platform_id", String(platformId));
  } else if (collectionId != null) {
    queryParams.append("collection_id", String(collectionId));
  } else if (virtualCollectionId != null) {
    queryParams.append("virtual_collection_id", virtualCollectionId);
  } else if (smartCollectionId != null) {
    queryParams.append("smart_collection_id", String(smartCollectionId));
  } else if (romIDs && romIDs.length > 0) {
    queryParams.append("rom_ids", romIDs.join(","));
  } else {
    return;
  }
  if (filename) queryParams.append("filename", filename);

  return triggerFileDownload(`/api/roms/download?${queryParams.toString()}`);
}

export type UpdateRom = SimpleRom & {
  artwork?: File | undefined;
  manual_metadata?: ManualMetadata | null;
  raw_metadata?: {
    igdb_metadata?: string;
    moby_metadata?: string;
    ss_metadata?: string;
    launchbox_metadata?: string;
    hasheous_metadata?: string;
    flashpoint_metadata?: string;
    hltb_metadata?: string;
    steam_metadata?: string;
    gog_metadata?: string;
    arcadedb_metadata?: string;
    ifdb_metadata?: string;
  };
};

async function updateRom({
  rom,
  removeCover = false,
  unmatch = false,
  rematch = false,
  lock = [],
  unlock = [],
}: {
  rom: UpdateRom;
  removeCover?: boolean;
  unmatch?: boolean;
  /** The edit applies a match, so locked fields keep their stored values. */
  rematch?: boolean;
  /** Fields to lock, on top of the ones the edit changes. */
  lock?: LockableField[];
  /** Fields to unlock; the server still keeps every other stored lock. */
  unlock?: LockableField[];
}) {
  const toFormIdValue = (value: number | string | null | undefined): string =>
    value === null || value === undefined ? "" : String(value);

  const fields: FormInputField<UpdateRomInput>[] = [
    ["name", rom.name],
    ["name_sort_key", rom.name_sort_key ?? ""],
    ["fs_name", rom.fs_name],
    ["summary", rom.summary],
    ["igdb_id", toFormIdValue(rom.igdb_id)],
    ["sgdb_id", toFormIdValue(rom.sgdb_id)],
    ["moby_id", toFormIdValue(rom.moby_id)],
    ["ss_id", toFormIdValue(rom.ss_id)],
    ["launchbox_id", toFormIdValue(rom.launchbox_id)],
    ["ra_id", toFormIdValue(rom.ra_id)],
    ["flashpoint_id", toFormIdValue(rom.flashpoint_id)],
    ["hasheous_id", toFormIdValue(rom.hasheous_id)],
    ["tgdb_id", toFormIdValue(rom.tgdb_id)],
    ["hltb_id", toFormIdValue(rom.hltb_id)],
    ["demozoo_id", toFormIdValue(rom.demozoo_id)],
    ["pouet_id", toFormIdValue(rom.pouet_id)],
    ["csdb_id", toFormIdValue(rom.csdb_id)],
    ["steam_id", toFormIdValue(rom.steam_id)],
    ["gog_id", toFormIdValue(rom.gog_id)],
    ["arcadedb_id", toFormIdValue(rom.arcadedb_id)],
    ["ifdb_id", toFormIdValue(rom.ifdb_id)],
    ["libretro_id", toFormIdValue(rom.libretro_id)],
  ];

  if (rom.manual_metadata) {
    fields.push(["raw_manual_metadata", JSON.stringify(rom.manual_metadata)]);
  }

  if (lock.length) fields.push(["lock_fields", JSON.stringify(lock)]);
  if (unlock.length) fields.push(["unlock_fields", JSON.stringify(unlock)]);

  for (const [provider, raw] of Object.entries(rom.raw_metadata ?? {})) {
    if (raw) {
      fields.push([`raw_${provider}` as keyof UpdateRomInput, raw]);
    }
  }

  // Don't set url_cover on manual artwork upload
  if (rom.artwork) {
    fields.push(["artwork", rom.artwork]);
  } else {
    fields.push(["url_cover", rom.url_cover]);
  }
  const formData = buildFormInput<UpdateRomInput>(fields);

  return api.put<DetailedRom>(`/roms/${rom.id}`, formData, {
    params: {
      remove_cover: removeCover,
      unmatch_metadata: unmatch,
      rematch,
    },
  });
}

async function uploadManuals({
  romId,
  filesToUpload,
}: {
  romId: number;
  filesToUpload: File[];
}) {
  const uploadStore = storeUpload();

  const promises = filesToUpload.map((file) => {
    const formData = new FormData();
    formData.append(file.name, file);

    uploadStore.start(file.name);
    return new Promise((resolve, reject) => {
      api
        .post(`/roms/${romId}/manuals`, formData, {
          headers: {
            "Content-Type": "multipart/form-data",
            "X-Upload-Filename": file.name,
          },
          params: {},
          onUploadProgress: (progressEvent: AxiosProgressEvent) => {
            uploadStore.update(file.name, progressEvent);
          },
        })
        .then(resolve)
        .catch((error) => {
          uploadStore.fail(file.name, error.response?.data?.detail);
          reject(toError(error));
        });
    });
  });

  return Promise.allSettled(promises);
}

async function removeManual({ romId }: { romId: number }) {
  return api.delete<DetailedRom>(`/roms/${romId}/manuals`);
}

/** The kinds of artwork a ROM's platform media folders hold; the edit endpoint refuses the rest. */
export type MediaFolderType = Exclude<
  MetadataMediaType,
  "screenshot" | "manual" | "video_normalized"
>;

// Display order, as a record so a new media type can't be left out.
export const MEDIA_FOLDER_TYPES = Object.keys({
  box2d: true,
  box2d_back: true,
  box2d_side: true,
  box3d: true,
  physical: true,
  title_screen: true,
  fanart: true,
  logo: true,
  marquee: true,
  bezel: true,
  miximage: true,
  miximage_v2: true,
  video: true,
} satisfies Record<MediaFolderType, true>) as MediaFolderType[];

export function isMediaFolderType(slot: string): slot is MediaFolderType {
  return (MEDIA_FOLDER_TYPES as string[]).includes(slot);
}

/** Put a file in the ROM's platform media folder as its `mediaType` artwork. */
async function uploadRomMedia({
  romId,
  mediaType,
  file,
}: {
  romId: number;
  mediaType: MediaFolderType;
  file: File;
}) {
  const formData = buildFormInput<UpdateRomInput>([["media_file", file]]);
  return api.put<DetailedRom>(`/roms/${romId}`, formData, {
    headers: { "Content-Type": "multipart/form-data" },
    params: { media_type: mediaType },
  });
}

/** Delete the ROM's media folder file for `mediaType`, so scraped art shows again. */
async function removeRomMedia({
  romId,
  mediaType,
}: {
  romId: number;
  mediaType: MediaFolderType;
}) {
  return api.put<DetailedRom>(`/roms/${romId}`, new FormData(), {
    params: { remove_media: [mediaType] },
  });
}

async function redownloadManual({ romId }: { romId: number }) {
  return api.post(`/roms/${romId}/manuals/redownload`);
}

async function uploadSoundtracks({
  romId,
  filesToUpload,
}: {
  romId: number;
  filesToUpload: File[];
}) {
  const uploadStore = storeUpload();

  const promises = filesToUpload.map((file) => {
    const formData = new FormData();
    formData.append(file.name, file);

    uploadStore.start(file.name);
    return new Promise((resolve, reject) => {
      api
        .post(`/roms/${romId}/soundtracks`, formData, {
          headers: {
            "Content-Type": "multipart/form-data",
            "X-Upload-Filename": file.name,
          },
          params: {},
          onUploadProgress: (progressEvent: AxiosProgressEvent) => {
            uploadStore.update(file.name, progressEvent);
          },
        })
        .then(resolve)
        .catch((error) => {
          uploadStore.fail(file.name, error.response?.data?.detail);
          reject(toError(error));
        });
    });
  });

  return Promise.allSettled(promises);
}

async function removeSoundtrack({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.delete(`/roms/${romId}/soundtracks/${fileId}`);
}

async function removeScreenshot({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.delete(`/roms/${romId}/screenshots/${fileId}`);
}

async function getSoundtrackMetadata({
  romId,
  ...config
}: {
  romId: number;
  signal?: AbortSignal;
}) {
  return api.get<SoundtrackTrackMetaSchema[]>(
    `/roms/${romId}/soundtracks/metadata`,
    config,
  );
}

async function uploadManualFiles({
  romId,
  filesToUpload,
}: {
  romId: number;
  filesToUpload: File[];
}) {
  const uploadStore = storeUpload();

  const promises = filesToUpload.map((file) => {
    const formData = new FormData();
    formData.append(file.name, file);

    uploadStore.start(file.name);
    return new Promise((resolve, reject) => {
      api
        .post(`/roms/${romId}/manuals/files`, formData, {
          headers: {
            "Content-Type": "multipart/form-data",
            "X-Upload-Filename": file.name,
          },
          params: {},
          onUploadProgress: (progressEvent: AxiosProgressEvent) => {
            uploadStore.update(file.name, progressEvent);
          },
        })
        .then(resolve)
        .catch((error) => {
          uploadStore.fail(file.name, error.response?.data?.detail);
          reject(toError(error));
        });
    });
  });

  return Promise.allSettled(promises);
}

async function deleteManualFile({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.delete(`/roms/${romId}/manuals/files/${fileId}`);
}

async function deleteRomFile({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.delete(`/roms/${romId}/files/${fileId}`);
}

async function deleteWalkthroughFile({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.delete(`/roms/${romId}/walkthroughs/files/${fileId}`);
}

async function addGamefaqsWalkthrough({
  romId,
  url,
}: {
  romId: number;
  url: string;
}) {
  return api.post(`/roms/${romId}/walkthroughs/gamefaqs`, { url });
}

async function getFileProgress({
  romId,
  fileId,
}: {
  romId: number;
  fileId: number;
}) {
  return api.get<RomFileUserSchema>(`/roms/${romId}/files/${fileId}/progress`);
}

async function updateFileProgress({
  romId,
  fileId,
  data,
}: {
  romId: number;
  fileId: number;
  data: { progress?: number; last_page?: number | null; finished?: boolean };
}) {
  return api.put<RomFileUserSchema>(
    `/roms/${romId}/files/${fileId}/progress`,
    data,
  );
}

async function updateUserRomProps({
  romId,
  data,
  updateLastPlayed = false,
  removeLastPlayed = false,
}: {
  romId: number;
  data: Partial<RomUserData>;
  updateLastPlayed?: boolean;
  removeLastPlayed?: boolean;
}) {
  const params = new URLSearchParams();
  if (updateLastPlayed) {
    params.set("update_last_played", "true");
  } else if (removeLastPlayed) {
    params.set("remove_last_played", "true");
  }
  const query = params.toString();
  return api.put<RomUserSchema>(
    `/roms/${romId}/props${query ? `?${query}` : ""}`,
    data,
  );
}

async function deleteRoms({
  roms,
  deleteFromFs = [],
}: {
  roms: SimpleRom[];
  deleteFromFs: number[];
}) {
  const payload: DeleteRomsInput = {
    roms: roms.map((r) => r.id),
    delete_from_fs: deleteFromFs,
  };
  return api.post<BulkOperationResponse>("/roms/delete", payload);
}

type RomLocksTarget = { romIds?: number[]; platformId?: number };

function romLocksScope({ romIds, platformId }: RomLocksTarget): RomLocksScope {
  return { rom_ids: romIds ?? null, platform_id: platformId ?? null };
}

/** Count how many of the given ROMs, a platform's ROMs, or the whole library lock each field. */
async function getRomLocksSummary(target: RomLocksTarget) {
  return api.post<RomLocksSummary>(
    "/roms/locks/summary",
    romLocksScope(target),
  );
}

/** Lock or unlock fields on the given ROMs, a platform's ROMs, or the whole library. */
async function setRomLocks({
  fields,
  locked,
  ...target
}: RomLocksTarget & { fields: LockableField[]; locked: boolean }) {
  const payload: RomLocksUpdate = { ...romLocksScope(target), fields, locked };
  return api.post<BulkOperationResponse>("/roms/locks", payload);
}

// Multi-note management functions
async function createRomNote({
  romId,
  noteData,
}: {
  romId: number;
  noteData: {
    title: string;
    content?: string;
    is_public?: boolean;
    tags?: string[];
  };
}) {
  return api.post<UserNoteSchema>(`/roms/${romId}/notes`, noteData);
}

async function updateRomNote({
  romId,
  noteId,
  noteData,
}: {
  romId: number;
  noteId: number;
  noteData: {
    title?: string;
    content?: string;
    is_public?: boolean;
    tags?: string[];
  };
}) {
  return api.put<UserNoteSchema>(`/roms/${romId}/notes/${noteId}`, noteData);
}

async function deleteRomNote({
  romId,
  noteId,
}: {
  romId: number;
  noteId: number;
}) {
  return api.delete<UserNoteSchema>(`/roms/${romId}/notes/${noteId}`);
}

async function getRomNotes({
  romId,
  publicOnly = false,
  search,
  tags,
}: {
  romId: number;
  publicOnly?: boolean;
  search?: string;
  tags?: string[];
}) {
  return api.get<UserNoteSchema[]>(`/roms/${romId}/notes`, {
    params: {
      public_only: publicOnly,
      search,
      tags: tags?.join(","),
    },
  });
}

async function getRomFilters() {
  return api.get<RomFiltersDict>("/roms/filters");
}

/** The scope a gallery's filter dropdowns draw their options from. */
export type FilterValuesParams = Pick<
  GetRomsParams,
  | "searchTerm"
  | "platformIds"
  | "platformsLogic"
  | "collectionId"
  | "virtualCollectionId"
  | "smartCollectionId"
>;

async function getFilterValues({
  signal,
  ...params
}: FilterValuesParams & { signal?: AbortSignal }) {
  const query = buildGetRomsQuery(params);
  return api.get<RomFiltersDict>("/roms/filter-values", {
    params: {
      search_term: query.search_term,
      platform_ids: query.platform_ids,
      platforms_logic: query.platforms_logic,
      collection_id: query.collection_id,
      virtual_collection_id: query.virtual_collection_id,
      smart_collection_id: query.smart_collection_id,
    },
    ...(signal ? { signal } : {}),
  });
}

export default {
  uploadRoms,
  getRoms,
  getRecentRoms,
  getRecentPlayedRoms,
  getSimilarRoms,
  getRecommendedRoms,
  getRom,
  getRomSimple,
  getRandomRom,
  getRomByMetadataProvider,
  getRomsByRaIds,
  downloadRom,
  probeFormatDownload,
  bulkDownloadRoms,
  searchRom,
  createPhysicalRom,
  updateRom,
  uploadManuals,
  removeManual,
  redownloadManual,
  uploadRomMedia,
  removeRomMedia,
  uploadManualFiles,
  deleteManualFile,
  deleteRomFile,
  deleteWalkthroughFile,
  addGamefaqsWalkthrough,
  getFileProgress,
  updateFileProgress,
  uploadSoundtracks,
  removeSoundtrack,
  getSoundtrackMetadata,
  removeScreenshot,
  updateUserRomProps,
  deleteRoms,
  getRomLocksSummary,
  setRomLocks,
  createRomNote,
  updateRomNote,
  deleteRomNote,
  getRomNotes,
  getRomFilters,
  getFilterValues,
};
