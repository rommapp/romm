/* eslint-disable vue/one-component-per-file */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, ref } from "vue";
import { SKELETON_DELAY_MS } from "@/composables/useLoadingPhase";
import {
  RECENT_PLAYED_ROMS_LIMIT,
  RECENT_ROMS_LIMIT,
  RECOMMENDED_ROMS_LIMIT,
} from "@/services/api/rom";
import storeAuth from "@/stores/auth";
import storeCollections, { type Collection } from "@/stores/collections";
import storePlatforms, { type Platform } from "@/stores/platforms";
import storeRoms, { type SimpleRom } from "@/stores/roms";
import { useStreamingStore, type JoinableSession } from "@/stores/streaming";
import { collectionFixture } from "@/utils/collection.fixtures";
import { platformFixture } from "@/utils/platform.fixtures";
import { detailedRomFixture, romFixture } from "@/utils/rom.fixtures";
import { userFixture } from "@/utils/user.fixtures";
import Home from "./Home.vue";

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    // Renders interpolated values alongside the key, so a caption that drops
    // its parameter fails here instead of passing on the bare key.
    t: (key: string, params?: unknown[]) =>
      [key, ...(params ?? [])].filter(Boolean).join(":"),
  }),
}));

const { getLibraryInfo, getRecommendedRoms, getRomByMetadataProvider } =
  vi.hoisted(() => ({
    getLibraryInfo: vi.fn(),
    getRecommendedRoms: vi.fn(),
    getRomByMetadataProvider: vi.fn(),
  }));

vi.mock("@/services/api/setup", () => ({
  default: { getLibraryInfo },
}));

// Only the feed request is stubbed; the limit constants come from the real
// module so these tests assert against the numbers the view actually reads.
vi.mock("@/services/api/rom", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/services/api/rom")>();
  return {
    ...actual,
    default: {
      ...actual.default,
      getRecommendedRoms,
      getRomByMetadataProvider,
    },
  };
});

vi.mock("@/lib", () => ({
  RChip: defineComponent({ template: "<span><slot /></span>" }),
  RDivider: defineComponent({ template: "<hr />" }),
  RIcon: defineComponent({ template: "<i />" }),
  RSkeletonBlock: defineComponent({ template: "<div />" }),
}));

vi.mock("@/components/Collections/CollectionTile.vue", () => ({
  default: defineComponent({ template: "<div />" }),
}));

vi.mock("@/components/GameCard", () => ({
  GameCard: defineComponent({ template: "<div />" }),
  GameCardSkeleton: defineComponent({
    template: '<div data-test="game-skeleton" />',
  }),
}));

vi.mock("@/components/shared/CardRow.vue", () => ({
  default: defineComponent({
    props: {
      title: { type: String, default: "" },
      count: { type: Number, default: undefined },
    },
    // Surfaces the count, so a test can tell which rows withhold it while the
    // list behind them is still in flight.
    template:
      '<section><h2>{{ title }}</h2><span data-test="row-count">{{ count }}</span><slot /></section>',
  }),
}));

vi.mock("@/components/Home/LiveSessionCard.vue", () => ({
  default: defineComponent({ template: "<div data-test='live' />" }),
}));

vi.mock("@/components/Home/RecentAchievementCard.vue", () => ({
  default: defineComponent({
    props: { item: { type: Object, required: true } },
    template:
      '<div data-test="achievement" :data-icon="item.iconUrl">{{ item.title }} / {{ item.romName }}</div>',
  }),
}));

vi.mock("@/composables/useSocketEvent", () => ({
  useSocketEvent: vi.fn(),
}));

vi.mock("@/components/Home/Widgets/WidgetBar.vue", () => ({
  default: defineComponent({ template: "<div />" }),
}));

vi.mock("@/components/Platforms/PlatformTile.vue", () => ({
  default: defineComponent({ template: "<div />" }),
}));

vi.mock("@/composables/useGridNav", () => ({
  useGridNav: vi.fn(),
}));

vi.mock("@/composables/useWebpSupport", () => ({
  useWebpSupport: () => ({
    supportsWebp: ref(false),
    toWebp: (url: string) => url,
  }),
}));

vi.mock("@/composables/useUISettings", () => ({
  useUISettings: () => ({
    showHomeWidgets: ref(true),
    showRecentRoms: ref(true),
    showContinuePlaying: ref(true),
    showRecommendations: ref(true),
    showPlatforms: ref(true),
    showCollections: ref(true),
    showSmartCollections: ref(false),
    showVirtualCollections: ref(false),
    virtualCollectionType: ref("collection"),
  }),
}));

function platform(id: number): Platform {
  return platformFixture({
    id,
    name: `Platform ${id}`,
    slug: `platform-${id}`,
    rom_count: 12,
  });
}

function collection(id: number): Collection {
  return collectionFixture({ id, name: `Collection ${id}`, rom_count: 3 });
}

function rom(id: number): SimpleRom {
  return romFixture({ id, name: `Rom ${id}` });
}

/**
 * Resolve on a later microtask, the way a real request does. Anything
 * asserting on the home page's initial-load ordering has to see the
 * stores fill in after setup, not during it.
 */
async function afterRoundTrip<T>(populate: () => T): Promise<T> {
  await Promise.resolve();
  return populate();
}

/** Wire up every home page fetch; `populated` decides what comes back. */
function stubHomeFetches(populated: boolean) {
  const platforms = storePlatforms();
  const collections = storeCollections();
  const roms = storeRoms();

  vi.spyOn(platforms, "fetchPlatforms").mockImplementation(() => {
    platforms.fetchingPlatforms = true;
    return afterRoundTrip(() => {
      const loaded = populated ? [platform(1)] : [];
      platforms.set(loaded);
      platforms.fetchingPlatforms = false;
      return loaded;
    });
  });

  vi.spyOn(collections, "fetchCollections").mockImplementation(() => {
    collections.fetchingCollections = true;
    return afterRoundTrip(() => {
      const loaded = populated ? [collection(1)] : [];
      collections.setCollections(loaded);
      collections.fetchingCollections = false;
      return loaded;
    });
  });

  vi.spyOn(collections, "fetchSmartCollections").mockImplementation(() => {
    collections.fetchingSmartCollections = true;
    return afterRoundTrip(() => {
      collections.fetchingSmartCollections = false;
      return [];
    });
  });

  vi.spyOn(collections, "fetchVirtualCollections").mockImplementation(() => {
    collections.fetchingVirtualCollections = true;
    return afterRoundTrip(() => {
      collections.fetchingVirtualCollections = false;
      return [];
    });
  });

  vi.spyOn(roms, "fetchRecentRoms").mockImplementation(() =>
    afterRoundTrip(() => {
      const loaded = populated ? [rom(1)] : [];
      roms.setRecentRoms(loaded);
      return loaded;
    }),
  );

  vi.spyOn(roms, "fetchContinuePlayingRoms").mockImplementation(() =>
    afterRoundTrip(() => {
      const loaded = populated ? [rom(2)] : [];
      roms.setContinuePlayingRoms(loaded);
      return loaded;
    }),
  );

  return { platforms, collections, roms };
}

/** Hold every dashboard row in its loading state: a request that never settles
 *  leaves each `fetching*` flag set, since the view clears it in a `finally`. */
function holdRowsLoading() {
  const pending = () => new Promise<never>(() => {});
  const { platforms, collections, roms } = stubHomeFetches(true);

  platforms.fetchingPlatforms = true;
  vi.spyOn(platforms, "fetchPlatforms").mockImplementation(pending);
  collections.fetchingCollections = true;
  vi.spyOn(collections, "fetchCollections").mockImplementation(pending);

  vi.spyOn(roms, "fetchRecentRoms").mockImplementation(pending);
  vi.spyOn(roms, "fetchContinuePlayingRoms").mockImplementation(pending);
  getRecommendedRoms.mockReturnValue(pending());
}

function mountHome() {
  return mount(Home, {
    global: {
      stubs: { RouterLink: defineComponent({ template: "<a><slot /></a>" }) },
    },
  });
}

/** Mounts with every row still loading, past the delay before skeletons show. */
async function mountLoadingHome() {
  holdRowsLoading();
  vi.useFakeTimers();
  try {
    const wrapper = mountHome();
    await vi.advanceTimersByTimeAsync(SKELETON_DELAY_MS);
    return wrapper;
  } finally {
    vi.useRealTimers();
  }
}

/** The section a card row renders into, located by its heading. */
function findRow(wrapper: ReturnType<typeof mountHome>, title: string) {
  return wrapper.findAll("section").find((s) => s.text().startsWith(title));
}

describe("Home", () => {
  beforeEach(() => {
    getLibraryInfo.mockReset();
    getLibraryInfo.mockResolvedValue({
      data: { library_ready: true, existing_platforms: [] },
    });
    getRecommendedRoms.mockReset();
    getRecommendedRoms.mockResolvedValue({ data: [] });
    getRomByMetadataProvider.mockReset();
  });

  it("lists the newest unlocks of library games only", async () => {
    stubHomeFetches(true);
    storeAuth().setCurrentUser(
      userFixture({
        ra_progression: {
          total: 2,
          results: [
            {
              rom_ra_id: 10,
              max_possible: 2,
              num_awarded: 2,
              num_awarded_hardcore: 0,
              image_icon: "/Images/000010.png",
              earned_achievements: [
                {
                  id: "a",
                  ra_id: 1,
                  title: "Old",
                  date: "2026-01-01 10:00:00",
                },
                {
                  id: "b",
                  ra_id: 2,
                  title: "New",
                  date: "2026-03-01 10:00:00",
                },
              ],
            },
            {
              rom_ra_id: 20,
              max_possible: 1,
              num_awarded: 1,
              num_awarded_hardcore: 0,
              earned_achievements: [
                { id: "c", ra_id: 3, title: "Elsewhere", date: "2026-02-01" },
              ],
            },
          ],
        },
      }),
    );
    getRomByMetadataProvider.mockImplementation(({ id }: { id: number }) =>
      id === 10
        ? Promise.resolve({
            data: detailedRomFixture({ id: 7, name: "Sonic" }),
          })
        : Promise.reject(new Error("404")),
    );

    const wrapper = mountHome();
    await flushPromises();

    expect(
      wrapper.findAll('[data-test="achievement"]').map((c) => c.text()),
    ).toEqual(["New / Sonic", "Old / Sonic"]);
  });

  it("looks past recent games missing from the library", async () => {
    stubHomeFetches(true);
    // Twenty newer games are not in the library; game 1 is.
    const results = Array.from({ length: 21 }, (_, i) => ({
      rom_ra_id: i + 1,
      max_possible: 1,
      num_awarded: 1,
      num_awarded_hardcore: 0,
      earned_achievements: [
        {
          id: `b${i + 1}`,
          ra_id: i + 1,
          title: `A${i + 1}`,
          date: `2026-01-${String(i + 1).padStart(2, "0")}`,
        },
      ],
    }));
    storeAuth().setCurrentUser(
      userFixture({ ra_progression: { total: results.length, results } }),
    );
    getRomByMetadataProvider.mockImplementation(({ id }: { id: number }) =>
      id === 1
        ? Promise.resolve({
            data: detailedRomFixture({ id: 7, name: "Sonic" }),
          })
        : Promise.reject(new Error("404")),
    );

    const wrapper = mountHome();
    await flushPromises();

    expect(
      wrapper.findAll('[data-test="achievement"]').map((c) => c.text()),
    ).toEqual(["A1 / Sonic"]);
  });

  it.each([
    [
      "/Images/000010.png",
      "https://media.retroachievements.org/Images/000010.png",
    ],
    ["//evil.example/x.png", undefined],
    ["@evil.example/x.png", undefined],
  ])("keeps the game icon %s on the RA media host", async (path, expected) => {
    stubHomeFetches(true);
    storeAuth().setCurrentUser(
      userFixture({
        ra_progression: {
          total: 1,
          results: [
            {
              rom_ra_id: 10,
              max_possible: 1,
              num_awarded: 1,
              num_awarded_hardcore: 0,
              image_icon: path,
              earned_achievements: [
                { id: "a", ra_id: 1, title: "First", date: "2026-01-01" },
              ],
            },
          ],
        },
      }),
    );
    getRomByMetadataProvider.mockResolvedValue({
      data: detailedRomFixture({ id: 7, name: "Sonic" }),
    });

    const wrapper = mountHome();
    await flushPromises();

    expect(
      wrapper.find('[data-test="achievement"]').attributes("data-icon"),
    ).toBe(expected);
  });

  it("never walks the filesystem for a populated library", async () => {
    stubHomeFetches(true);

    const wrapper = mountHome();

    expect(wrapper.find(".page-head-band").exists()).toBe(false);

    // Setup has run but nothing has resolved: the stores are still empty,
    // which is exactly the transient state that used to fire the request.
    expect(getLibraryInfo).not.toHaveBeenCalled();

    await flushPromises();

    expect(getLibraryInfo).not.toHaveBeenCalled();
    expect(wrapper.text()).not.toContain("home.empty-headline");
  });

  it("fetches the filesystem hint once the library is confirmed empty", async () => {
    stubHomeFetches(false);

    const wrapper = mountHome();
    await flushPromises();

    expect(getLibraryInfo).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("home.empty-headline");
  });

  it("paints neither the sections nor the empty library while a load is still quick", async () => {
    holdRowsLoading();
    vi.useFakeTimers();
    const wrapper = mountHome();
    await vi.advanceTimersByTimeAsync(SKELETON_DELAY_MS - 1);

    expect(findRow(wrapper, "home.recently-added")).toBeUndefined();
    expect(wrapper.text()).not.toContain("home.empty-headline");

    await vi.advanceTimersByTimeAsync(1);

    expect(findRow(wrapper, "home.recently-added")).toBeDefined();
  });

  it("renders the recommendations row with its per-card reason", async () => {
    stubHomeFetches(true);
    getRecommendedRoms.mockResolvedValue({
      data: [
        {
          rom: rom(7),
          score: 0.8,
          reasons: [{ facet: "franchise", value: "Metroid" }],
          seed_rom_id: 1,
          seed_rom_name: "Super Metroid",
        },
      ],
    });

    const wrapper = mountHome();
    await flushPromises();

    expect(getRecommendedRoms).toHaveBeenCalledTimes(1);
    const caption = wrapper.find(".rec-reason");
    expect(caption.text()).toBe("Super Metroid");
    expect(caption.attributes("title")).toBe(
      "recommendations.because-you-played:Super Metroid",
    );
    // The count arrives with the list, so the chip appears once it means
    // something.
    expect(
      findRow(wrapper, "recommendations.for-you")
        ?.find('[data-test="row-count"]')
        .text(),
    ).toBe("1");
  });

  it("hides the recommendations row when the feed comes back empty", async () => {
    stubHomeFetches(true);

    const wrapper = mountHome();
    await flushPromises();

    expect(wrapper.text()).not.toContain("recommendations.for-you");
  });

  it.each([
    ["home.continue-playing", RECENT_PLAYED_ROMS_LIMIT],
    ["recommendations.for-you", RECOMMENDED_ROMS_LIMIT],
    ["home.recently-added", RECENT_ROMS_LIMIT],
  ])("paints one skeleton per requested slot in %s", async (title, limit) => {
    const wrapper = await mountLoadingHome();

    const row = findRow(wrapper, title);

    expect(row?.findAll('[data-test="game-skeleton"]')).toHaveLength(limit);
  });

  it.each([
    "home.continue-playing",
    "recommendations.for-you",
    "home.recently-added",
    "common.platforms",
    "common.collections",
  ])("withholds %s's count until its list lands", async (title) => {
    const wrapper = await mountLoadingHome();

    // The list has not resolved, so the count is unknown: a 0 here would be a
    // number the row is about to replace.
    expect(
      findRow(wrapper, title)?.find('[data-test="row-count"]').text(),
    ).toBe("");
  });

  it("reserves the reason caption under every recommended placeholder", async () => {
    const wrapper = await mountLoadingHome();

    const units = findRow(wrapper, "recommendations.for-you")?.findAll(
      ".r-home__rec",
    );

    expect(units).toHaveLength(RECOMMENDED_ROMS_LIMIT);
    // Only the recommended cards carry a caption, so a placeholder that skips it
    // leaves the row shorter than the one replacing it.
    expect(
      units?.every((unit) => unit.find(".r-home__rec-caption").exists()),
    ).toBe(true);
  });

  it("keeps the home page usable when the feed request fails", async () => {
    stubHomeFetches(true);
    getRecommendedRoms.mockRejectedValue(new Error("index not built"));

    const wrapper = mountHome();
    await flushPromises();

    // An unbuilt index must not surface as an error or block the rest of
    // the dashboard from rendering.
    expect(wrapper.text()).not.toContain("recommendations.for-you");
    expect(wrapper.text()).not.toContain("home.empty-headline");
  });

  it("polls live sessions only while the tab is visible and streaming is on", async () => {
    stubHomeFetches(true);
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const visibility = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("hidden");
    const streaming = useStreamingStore();
    const fetchJoinable = vi
      .spyOn(streaming, "fetchJoinableSessions")
      .mockResolvedValue(undefined);
    streaming.config.enabled = true;
    mountHome();
    await flushPromises();
    fetchJoinable.mockClear();

    vi.advanceTimersByTime(60_000);
    expect(fetchJoinable).not.toHaveBeenCalled();

    visibility.mockReturnValue("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await flushPromises();
    expect(fetchJoinable).toHaveBeenCalledTimes(1);

    streaming.config.enabled = false;
    await flushPromises();
    vi.advanceTimersByTime(60_000);
    expect(fetchJoinable).toHaveBeenCalledTimes(1);
  });

  it("shows the live row only while someone hosts a multiplayer session", async () => {
    stubHomeFetches(true);
    const streaming = useStreamingStore();
    const fetchJoinable = vi
      .spyOn(streaming, "fetchJoinableSessions")
      .mockResolvedValue(undefined);

    const wrapper = mountHome();
    await flushPromises();

    expect(fetchJoinable).not.toHaveBeenCalled();
    expect(wrapper.text()).not.toContain("home.live-sessions");

    streaming.config.enabled = true;
    await flushPromises();
    expect(fetchJoinable).toHaveBeenCalledTimes(1);

    streaming.joinableSessions = [
      {
        container: "http://box:3010",
        label: null,
        platform: "ps2",
        rom_id: 7,
        rom_name: "Game",
        host_username: "ana",
        claimed_at: null,
        platform_id: 1,
        platform_display_name: "PlayStation 2",
        path_cover_small: null,
        path_cover_large: null,
        url_cover: null,
      } satisfies JoinableSession,
    ];
    await flushPromises();

    expect(wrapper.text()).toContain("home.live-sessions");
    expect(wrapper.findAll("[data-test='live']")).toHaveLength(1);

    streaming.joinableSessions = [];
    await flushPromises();
    expect(wrapper.text()).not.toContain("home.live-sessions");
    wrapper.unmount();
  });

  it("does not render the empty state before the initial loads settle", async () => {
    stubHomeFetches(false);

    const wrapper = mountHome();

    expect(wrapper.text()).not.toContain("home.empty-headline");

    await flushPromises();

    expect(wrapper.text()).toContain("home.empty-headline");
  });
});
