import { describe, expect, it } from "vitest";
import type { Composer } from "vue-i18n";
import { platformFixture } from "@/utils/platform.fixtures";
import {
  buildSmartFilterCriteria,
  type GalleryFilterSnapshot,
  summarizeSmartFilterCriteria,
} from "./smartCollectionCriteria";

// Minimal i18n stub: returns the provided fallback (or the key). Cast to the
// real composer type since we only exercise the (key, fallback) overload.
const tStub = ((key: string, fallback?: string) =>
  fallback ?? key) as unknown as Composer["t"];

// Minimal "no filters set" snapshot; individual tests override fields.
function emptySnapshot(): GalleryFilterSnapshot {
  return {
    searchTerm: null,
    filterMatched: null,
    filterFavorites: null,
    filterDuplicates: null,
    filterPlayables: null,
    filterRA: null,
    filterSaves: null,
    filterStates: null,
    filterSoundtrack: null,
    filterMissing: null,
    filterPhysical: null,
    filterOwnedOnSteam: null,
    filterVerified: null,
    selectedPlatforms: [],
    platformsLogic: "any",
    selectedGenres: [],
    genresLogic: "any",
    selectedFranchises: [],
    franchisesLogic: "any",
    selectedCollections: [],
    collectionsLogic: "any",
    selectedCompanies: [],
    companiesLogic: "any",
    selectedPublishers: [],
    publishersLogic: "any",
    selectedDevelopers: [],
    developersLogic: "any",
    selectedAgeRatings: [],
    ageRatingsLogic: "any",
    selectedRegions: [],
    regionsLogic: "any",
    selectedLanguages: [],
    languagesLogic: "any",
    selectedPlayerCounts: [],
    playerCountsLogic: "any",
    selectedMetadataProviders: [],
    metadataProvidersLogic: "any",
    selectedTags: [],
    tagsLogic: "any",
    selectedReleaseTypes: [],
    releaseTypesLogic: "any",
    selectedStatuses: [],
    statusesLogic: "any",
    selectedLengthMinHours: null,
    selectedLengthMaxHours: null,
    selectedReleaseYearMin: null,
    selectedReleaseYearMax: null,
    selectedRatingMin: null,
    selectedRatingMax: null,
    selectedSizeMinBytes: null,
    selectedSizeMaxBytes: null,
  };
}

describe("buildSmartFilterCriteria — metadata providers", () => {
  it("serializes selected providers with their logic operator", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedMetadataProviders: ["igdb", "moby"],
      metadataProvidersLogic: "all",
    });

    expect(out.metadata_providers).toEqual(["igdb", "moby"]);
    expect(out.metadata_providers_logic).toBe("all");
  });

  it("omits the keys entirely when no provider is selected", () => {
    const out = buildSmartFilterCriteria(emptySnapshot());

    expect(out.metadata_providers).toBeUndefined();
    expect(out.metadata_providers_logic).toBeUndefined();
  });

  it("surfaces providers in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria(
      { metadata_providers: ["igdb"], metadata_providers_logic: "any" },
      tStub,
    );

    const row = rows.find((r) => r.key === "metadata_providers");
    expect(row).toBeDefined();
    expect(row?.values).toEqual(["igdb"]);
    expect(row?.logic).toBe("any");
  });
});

describe("buildSmartFilterCriteria — publishers and developers", () => {
  it("serializes publishers and developers with their logic operators", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedPublishers: ["Atari"],
      publishersLogic: "any",
      selectedDevelopers: ["Artech Studios"],
      developersLogic: "all",
    });

    expect(out.publishers).toEqual(["Atari"]);
    expect(out.publishers_logic).toBe("any");
    expect(out.developers).toEqual(["Artech Studios"]);
    expect(out.developers_logic).toBe("all");
  });

  it("omits the keys entirely when neither is selected", () => {
    const out = buildSmartFilterCriteria(emptySnapshot());

    expect(out.publishers).toBeUndefined();
    expect(out.developers).toBeUndefined();
  });

  it("surfaces publishers and developers in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria(
      {
        publishers: ["Atari"],
        publishers_logic: "any",
        developers: ["Artech Studios"],
        developers_logic: "any",
      },
      tStub,
    );

    expect(rows.find((r) => r.key === "publishers")?.values).toEqual(["Atari"]);
    expect(rows.find((r) => r.key === "developers")?.values).toEqual([
      "Artech Studios",
    ]);
  });
});

describe("buildSmartFilterCriteria: platforms", () => {
  const snes = platformFixture({ id: 3 });
  const gba = platformFixture({ id: 7 });

  it("stores an exclusion with its logic operator", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedPlatforms: [snes, gba],
      platformsLogic: "none",
    });

    expect(out.platform_ids).toEqual([3, 7]);
    expect(out.platforms_logic).toBe("none");
  });

  it("leaves the logic key out for an inclusion", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedPlatforms: [snes],
    });

    expect(out.platform_ids).toEqual([3]);
    expect(out.platforms_logic).toBeUndefined();
  });

  it("never excludes the platform of the route it was created on", () => {
    const out = buildSmartFilterCriteria(
      { ...emptySnapshot(), selectedPlatforms: [gba], platformsLogic: "none" },
      { currentPlatform: snes },
    );

    expect(out.platform_ids).toEqual([3]);
    expect(out.platforms_logic).toBeUndefined();
  });

  it("marks an exclusion in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria(
      { platform_ids: [3], platforms_logic: "none" },
      tStub,
      () => "SNES",
    );

    const row = rows.find((r) => r.key === "platform_ids");
    expect(row?.values).toEqual(["SNES"]);
    expect(row?.logic).toBe("none");
  });
});

describe("buildSmartFilterCriteria — tags", () => {
  it("serializes selected tags with their logic operator", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedTags: ["Proto", "Beta"],
      tagsLogic: "all",
    });

    expect(out.tags).toEqual(["Proto", "Beta"]);
    expect(out.tags_logic).toBe("all");
  });

  it("omits the keys entirely when no tag is selected", () => {
    const out = buildSmartFilterCriteria(emptySnapshot());

    expect(out.tags).toBeUndefined();
    expect(out.tags_logic).toBeUndefined();
  });

  it("surfaces tags in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria(
      { tags: ["Proto"], tags_logic: "any" },
      tStub,
    );

    const row = rows.find((r) => r.key === "tags");
    expect(row).toBeDefined();
    expect(row?.values).toEqual(["Proto"]);
    expect(row?.logic).toBe("any");
  });
});

describe("buildSmartFilterCriteria: release types", () => {
  it("serializes selected release types with their logic operator", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedReleaseTypes: ["hack", "translation"],
      releaseTypesLogic: "none",
    });

    expect(out.release_types).toEqual(["hack", "translation"]);
    expect(out.release_types_logic).toBe("none");
  });

  it("labels each release type through its locale key", () => {
    const rows = summarizeSmartFilterCriteria(
      { release_types: ["color_patch"], release_types_logic: "any" },
      ((key: string) => key) as unknown as Composer["t"],
    );

    const row = rows.find((r) => r.key === "release_types");
    expect(row?.values).toEqual(["rom.release-type-color-patch"]);
  });
});

describe("buildSmartFilterCriteria — soundtrack", () => {
  it("serializes the soundtrack filter", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      filterSoundtrack: true,
    });

    expect(out.has_soundtrack).toBe(true);
  });

  it("surfaces the soundtrack filter in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria({ has_soundtrack: true }, tStub);

    expect(rows).toContainEqual(
      expect.objectContaining({ key: "has_soundtrack" }),
    );
  });
});

describe("buildSmartFilterCriteria — saves and states", () => {
  it("serializes the saves and states filters", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      filterSaves: true,
      filterStates: true,
    });

    expect(out.has_saves).toBe(true);
    expect(out.has_states).toBe(true);
  });

  it("surfaces saves and states in the human-readable summary", () => {
    const rows = summarizeSmartFilterCriteria(
      { has_saves: true, has_states: true },
      tStub,
    );

    expect(rows).toContainEqual(expect.objectContaining({ key: "has_saves" }));
    expect(rows).toContainEqual(expect.objectContaining({ key: "has_states" }));
  });
});

describe("buildSmartFilterCriteria: owned on Steam", () => {
  it("serializes the filter and summarizes it", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      filterOwnedOnSteam: true,
    });

    expect(out.owned_on_steam).toBe(true);
    expect(summarizeSmartFilterCriteria(out, tStub)).toContainEqual(
      expect.objectContaining({ key: "owned_on_steam" }),
    );
  });
});

describe("buildSmartFilterCriteria — negative tri-state filters", () => {
  it("serializes `false` states instead of dropping them", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      filterMatched: false,
      filterSaves: false,
    });

    expect(out.matched).toBe(false);
    expect(out.has_saves).toBe(false);
  });

  it("omits tri-state keys only when the filter is unset (null)", () => {
    const out = buildSmartFilterCriteria(emptySnapshot());

    expect(out.matched).toBeUndefined();
    expect(out.favorite).toBeUndefined();
    expect(out.has_saves).toBeUndefined();
    expect(out.has_states).toBeUndefined();
    expect(out.has_soundtrack).toBeUndefined();
  });

  it("renders `false` values with their negative label in the summary", () => {
    const rows = summarizeSmartFilterCriteria({ matched: false }, tStub);

    const row = rows.find((r) => r.key === "matched");
    expect(row).toBeDefined();
    expect(row?.label).toBe("Unmatched");
  });
});

describe("buildSmartFilterCriteria — game length", () => {
  it("stores the hour bounds as seconds", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedLengthMinHours: 5,
      selectedLengthMaxHours: 20,
    });

    expect(out.hltb_main_story_min).toBe(5 * 3600);
    expect(out.hltb_main_story_max).toBe(20 * 3600);
  });

  it("leaves an open end out of the criteria", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedLengthMaxHours: 10,
    });

    expect(out).not.toHaveProperty("hltb_main_story_min");
    expect(out.hltb_main_story_max).toBe(10 * 3600);
  });

  it("summarizes the bounds back as hours", () => {
    const summary = summarizeSmartFilterCriteria(
      { hltb_main_story_min: 5 * 3600, hltb_main_story_max: 20 * 3600 },
      tStub,
      undefined,
      "en-US",
    );

    expect(summary.map((row) => row.values?.[0])).toEqual(["5h", "20h"]);
  });

  it("reports a fractional bound as saved", () => {
    const summary = summarizeSmartFilterCriteria(
      { hltb_main_story_min: 5.25 * 3600 },
      tStub,
      undefined,
      "en-US",
    );

    expect(summary.map((row) => row.values?.[0])).toEqual(["5.25h"]);
  });

  it("keeps a zero minimum, which still hides unknown-length games", () => {
    const summary = summarizeSmartFilterCriteria(
      { hltb_main_story_min: 0 },
      tStub,
      undefined,
      "en-US",
    );

    expect(summary.map((row) => row.values?.[0])).toEqual(["0h"]);
  });
});

describe("buildSmartFilterCriteria: release year", () => {
  it("stores both bounds", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedReleaseYearMin: 1990,
      selectedReleaseYearMax: 1999,
    });

    expect(out).toEqual({ release_year_min: 1990, release_year_max: 1999 });
  });

  it("leaves an open end out of the criteria", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedReleaseYearMax: 1989,
    });

    expect(out).toEqual({ release_year_max: 1989 });
  });

  it("summarizes the bounds as plain years", () => {
    const summary = summarizeSmartFilterCriteria(
      { release_year_min: 1990, release_year_max: 1999 },
      tStub,
    );

    expect(summary.map((row) => row.values)).toEqual([["1990"], ["1999"]]);
  });
});

describe("buildSmartFilterCriteria: rating and size", () => {
  it("stores the set bounds, zero included", () => {
    const out = buildSmartFilterCriteria({
      ...emptySnapshot(),
      selectedRatingMin: 0,
      selectedSizeMaxBytes: 949 * 1024 ** 2,
    });

    expect(out).toEqual({
      average_rating_min: 0,
      fs_size_bytes_max: 949 * 1024 ** 2,
    });
  });

  it("summarizes a size in a readable unit", () => {
    const summary = summarizeSmartFilterCriteria(
      { average_rating_min: 80, fs_size_bytes_max: 949 * 1024 ** 2 },
      tStub,
    );

    expect(summary.map((row) => row.values)).toEqual([["80"], ["949 MB"]]);
  });
});
