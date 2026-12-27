import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent, type Ref, ref } from "vue";
import type {
  EarnedAchievement,
  RAGameRomAchievement,
  RelatedGame,
  SteamAchievement,
} from "@/__generated__";
import type { InfoGridSection } from "@/app/components/GameDetails/InfoGrid.vue";
import { channelFixture } from "@/app/islands/snapshots/fixtures";
import storeAuth from "@/app/stores/auth";
import type { DetailedRom } from "@/app/stores/roms";
import { saveFixture, stateFixture } from "@/app/utils/assets.fixtures";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import { userFixture } from "@/app/utils/user.fixtures";
import GameDetails from "./GameDetails.vue";

const { route, routeRom, panel } = vi.hoisted(() => ({
  route: { query: {} as Record<string, string>, params: { rom: "1" } },
  // The mocked module fills this with the ref the view reads its ROM from.
  routeRom: { current: null as Ref<DetailedRom | null> | null },
  // Each tab panel renders a marker, so a test can tell which one is open.
  panel: (name: string) => ({
    default: { template: `<div data-test="panel-${name}" />` },
  }),
}));

vi.mock("vue-i18n");

vi.mock("vue-router", () => ({
  useRoute: () => route,
  useRouter: () => ({
    currentRoute: { value: { path: "/rom/1", query: route.query } },
    replace: vi.fn(),
  }),
  onBeforeRouteUpdate: vi.fn(),
  isNavigationFailure: () => false,
  NavigationFailureType: {},
}));

vi.mock("@/app/composables/useRouteRom", async () => {
  const { ref: vueRef } = await import("vue");
  routeRom.current = vueRef<DetailedRom | null>(null);
  return {
    useRouteRom: () => routeRom.current,
    romIdFromRoute: () => 1,
  };
});

vi.mock("@/app/services/api/rom", () => ({
  default: { getSimilarRoms: vi.fn(() => new Promise(() => {})) },
}));
const { fetchCurrentUser } = vi.hoisted(() => ({
  fetchCurrentUser: vi.fn(() => new Promise(() => {})),
}));
vi.mock("@/app/services/api/user", () => ({ default: { fetchCurrentUser } }));
vi.mock("@/app/services/pending-asset", () => ({
  pendingAssetKinds: vi.fn(() => Promise.resolve(new Set())),
}));
vi.mock("@/app/islands/streaming/store", () => ({
  useStreamingStore: () => ({ fetchJoinableSessions: vi.fn() }),
}));
vi.mock("@/app/composables/useUISettings", () => ({
  useUISettings: () => ({ showRecommendations: ref(false) }),
}));
const { setBgArt } = vi.hoisted(() => ({ setBgArt: vi.fn() }));
vi.mock("@/app/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => setBgArt,
}));
vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({ smAndDown: ref(false) }),
}));
vi.mock("@/app/composables/useRightStickScroll", () => ({
  useRightStickScroll: vi.fn(),
}));
vi.mock("@/app/composables/useRomScanRefresh", () => ({
  useRomScanRefresh: vi.fn(),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ warning: vi.fn() }),
}));
vi.mock("@/app/composables/usePageTitle", () => ({ usePageTitle: vi.fn() }));

vi.mock("@/lib", () => ({
  RTabNav: defineComponent({
    props: {
      modelValue: { type: String, default: "" },
      items: { type: Array, default: () => [] },
    },
    template: `<nav data-test="tabs" :data-active="modelValue">
      <span v-for="item in items" :key="item.id" data-test="tab" :data-badge="item.badge">{{ item.id }}</span>
    </nav>`,
  }),
}));

vi.mock("@/app/components/GameDetails/AchievementsTab.vue", () =>
  panel("achievements"),
);
vi.mock("@/app/components/GameDetails/ArcadeTab.vue", () => panel("arcade"));
vi.mock("@/app/components/GameDetails/CoverColumn.vue", () => panel("cover"));
vi.mock("@/app/components/GameDetails/FilesTab/FilesTab.vue", () =>
  panel("files"),
);
vi.mock("@/app/components/GameDetails/GameHeader.vue", () => panel("header"));
vi.mock("@/app/components/GameDetails/MediaTab.vue", () => panel("media"));
vi.mock("@/app/components/GameDetails/MetadataTab.vue", () =>
  panel("metadata"),
);
vi.mock("@/app/components/GameDetails/NotesTab.vue", () => panel("notes"));
vi.mock("@/app/components/GameDetails/OverviewTab.vue", () =>
  panel("overview"),
);
vi.mock("@/app/components/GameDetails/PatcherTab.vue", () => panel("patcher"));
vi.mock("@/app/components/GameDetails/PrevNextNav.vue", () =>
  panel("prev-next"),
);
vi.mock("@/app/components/GameDetails/SaveDataTab.vue", () =>
  panel("save-data"),
);

const achievement: RAGameRomAchievement = {
  ra_id: 1,
  title: "First",
  description: null,
  points: 5,
  num_awarded: null,
  num_awarded_hardcore: null,
  badge_id: "1",
  badge_url_lock: null,
  badge_path_lock: null,
  badge_url: null,
  badge_path: null,
  display_order: 1,
  type: null,
};

function romWith(achievements: RAGameRomAchievement[] | null): DetailedRom {
  return detailedRomFixture({
    ra_id: achievements ? 10210 : null,
    merged_ra_metadata: achievements ? { achievements } : null,
  });
}

function showRom(rom: DetailedRom) {
  if (!routeRom.current) throw new Error("useRouteRom mock not loaded");
  routeRom.current.value = rom;
}

async function mountDetails(rom: DetailedRom, tab?: string) {
  route.query = tab ? { tab } : {};
  showRom(rom);
  const wrapper = mount(GameDetails);
  await flushPromises();
  return wrapper;
}

const tabIds = (wrapper: Awaited<ReturnType<typeof mountDetails>>) =>
  wrapper.findAll('[data-test="tab"]').map((tab) => tab.text());

describe("GameDetails background art", () => {
  it("uses the provider cover when the ROM has no local one", async () => {
    setBgArt.mockClear();

    // The backend sends an empty string, not null, for a missing local cover.
    await mountDetails(
      detailedRomFixture({
        path_cover_large: "",
        path_cover_small: "",
        url_cover: "https://example.com/cover.png",
      }),
    );

    expect(setBgArt).toHaveBeenCalledWith("https://example.com/cover.png");
  });
});

describe("GameDetails overview headings", () => {
  it("passes each section's item count to its heading", async () => {
    const rom = detailedRomFixture();
    const wrapper = await mountDetails({
      ...rom,
      metadatum: {
        ...rom.metadatum,
        genres: ["Platform"],
        franchises: ["Metroid", "Smash Bros"],
      },
    });

    const overview = wrapper.findComponent(
      '[data-test="panel-overview"]',
    ) as VueWrapper;
    const sections = overview.vm.$attrs.sections as InfoGridSection[];
    const labels = sections.map((section) => section.label);
    expect(labels).toContain("rom.genres:1");
    expect(labels).toContain("rom.franchises:2");
  });
});

describe("GameDetails save data badge", () => {
  it("counts backups and own channels, not the rows channels hold", async () => {
    const wrapper = await mountDetails(
      detailedRomFixture({
        user_saves: [
          saveFixture({ id: 1 }),
          saveFixture({ id: 2, channel_id: "c1", slot: "autosave" }),
          saveFixture({ id: 3, channel_id: "c1" }),
        ],
        user_states: [
          stateFixture({ id: 4 }),
          stateFixture({ id: 5, channel_id: "c1" }),
        ],
        user_channels: [
          channelFixture({ id: "c1" }),
          channelFixture({ id: "c2", is_own: false }),
        ],
      }),
    );

    const badge = wrapper
      .findAll('[data-test="tab"]')
      .find((tab) => tab.text() === "save-data")
      ?.attributes("data-badge");
    expect(badge).toBe("3");
  });
});

describe("GameDetails achievements tab", () => {
  it("offers the tab when the ROM has achievements", async () => {
    const wrapper = await mountDetails(romWith([achievement]));

    expect(tabIds(wrapper)).toContain("achievements");
  });

  it.each([
    ["no RA match", null],
    ["an RA game with no set", []],
  ])("hides the tab for %s", async (_label, achievements) => {
    const wrapper = await mountDetails(romWith(achievements));

    expect(tabIds(wrapper)).not.toContain("achievements");
  });

  it("opens the overview for a ?tab= the ROM has no tab for", async () => {
    const wrapper = await mountDetails(romWith(null), "achievements");

    expect(wrapper.find('[data-test="tabs"]').attributes("data-active")).toBe(
      "overview",
    );
    expect(wrapper.find('[data-test="panel-overview"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="panel-achievements"]').exists()).toBe(
      false,
    );
  });

  it("reopens the achievements panel when the next ROM has a set", async () => {
    const wrapper = await mountDetails(romWith(null), "achievements");

    showRom(romWith([achievement]));
    await flushPromises();

    expect(tabIds(wrapper)).toContain("achievements");
    expect(wrapper.find('[data-test="panel-achievements"]').exists()).toBe(
      true,
    );
  });

  it("reloads the user's unlocks when the achievements tab opens", async () => {
    fetchCurrentUser.mockClear();

    await mountDetails(romWith([achievement]), "achievements");

    expect(fetchCurrentUser).toHaveBeenCalledOnce();
  });

  it("leaves the user alone on other tabs", async () => {
    fetchCurrentUser.mockClear();

    await mountDetails(romWith([achievement]));

    expect(fetchCurrentUser).not.toHaveBeenCalled();
  });

  it("opens the achievements panel from ?tab= when the ROM has a set", async () => {
    const wrapper = await mountDetails(romWith([achievement]), "achievements");

    expect(wrapper.find('[data-test="panel-achievements"]').exists()).toBe(
      true,
    );
  });
});

describe("GameDetails achievements badge", () => {
  // Three achievements that share one badge image.
  const shared = [1, 2, 3].map((ra_id) => ({
    ...achievement,
    ra_id,
    badge_id: "217206",
  }));

  function earn(earned: EarnedAchievement[]) {
    storeAuth().setCurrentUser(
      userFixture({
        ra_progression: {
          total: 1,
          results: [
            {
              rom_ra_id: 10210,
              max_possible: 3,
              num_awarded: earned.length,
              num_awarded_hardcore: 0,
              earned_achievements: earned,
            },
          ],
        },
      }),
    );
  }

  const badge = (wrapper: Awaited<ReturnType<typeof mountDetails>>) =>
    wrapper
      .findAll('[data-test="tab"]')
      .find((tab) => tab.text() === "achievements")
      ?.attributes("data-badge");

  it("counts each earned achievement that shares a badge", async () => {
    earn([
      { id: "217206", ra_id: 1, date: "2026-01-01" },
      { id: "217206", ra_id: 3, date: "2026-01-01" },
    ]);

    const wrapper = await mountDetails(romWith(shared));

    expect(badge(wrapper)).toBe("2/3");
  });

  it("counts a badge-only entry synced before achievement ids", async () => {
    earn([{ id: "217206", date: "2026-01-01" }]);

    const wrapper = await mountDetails(romWith(shared));

    expect(badge(wrapper)).toBe("3/3");
  });
});

describe("GameDetails DLCs", () => {
  const dlc = (id: number, name: string): RelatedGame => ({
    id,
    name,
    slug: name.toLowerCase().replaceAll(" ", "_"),
    type: "dlc",
    cover_url: "",
  });
  const IGDB_DLC = dlc(1, "Blood and Wine");
  const GOG_DLC = dlc(1207664663, "Hearts of Stone");

  async function overviewDlcs(rom: DetailedRom) {
    const wrapper = await mountDetails(rom);
    const overview = wrapper.findComponent(
      '[data-test="panel-overview"]',
    ) as VueWrapper;
    const attrs = overview.vm.$attrs;
    return { items: attrs.dlcs, source: attrs["dlcs-source"] };
  }

  it("shows IGDB's DLCs when IGDB lists any", async () => {
    const rom = detailedRomFixture({
      igdb_metadata: { dlcs: [IGDB_DLC] },
      gog_metadata: { dlcs: [GOG_DLC] },
    });

    expect(await overviewDlcs(rom)).toEqual({
      items: [IGDB_DLC],
      source: "igdb",
    });
  });

  it("falls back to GOG's DLCs when IGDB lists none", async () => {
    const rom = detailedRomFixture({
      igdb_metadata: { dlcs: [] },
      gog_metadata: { dlcs: [GOG_DLC] },
    });

    expect(await overviewDlcs(rom)).toEqual({
      items: [GOG_DLC],
      source: "gog",
    });
  });
});

describe("GameDetails Steam achievements", () => {
  const steamAchievement = (api_name: string): SteamAchievement => ({
    api_name,
    title: api_name,
    description: null,
    hidden: false,
    icon_url: null,
    icon_gray_url: null,
    icon_file: null,
    icon_gray_file: null,
    global_percent: null,
  });

  const steamRom = (ra: RAGameRomAchievement[] | null = null) =>
    detailedRomFixture({
      ...romWith(ra),
      steam_id: 620,
      steam_metadata: {
        achievements: ["ACH_A", "ACH_B", "ACH_C"].map(steamAchievement),
      },
    });

  function unlock(rom_steam_id: number, api_names: string[]) {
    storeAuth().setCurrentUser(
      userFixture({
        steam_progression: {
          total: 1,
          results: [
            {
              rom_steam_id,
              rtime_last_played: null,
              playtime_forever: 60,
              num_achievements: 3,
              num_unlocked: api_names.length,
              earned_achievements: api_names.map((api_name) => ({
                api_name,
                unlock_time: 1700000000,
              })),
            },
          ],
        },
      }),
    );
  }

  const badge = (wrapper: Awaited<ReturnType<typeof mountDetails>>) =>
    wrapper
      .findAll('[data-test="tab"]')
      .find((tab) => tab.text() === "achievements")
      ?.attributes("data-badge");

  it("offers the tab for a ROM with only Steam achievements", async () => {
    unlock(620, ["ACH_A"]);

    const wrapper = await mountDetails(steamRom());

    expect(tabIds(wrapper)).toContain("achievements");
    expect(badge(wrapper)).toBe("1/3");
  });

  it("ignores unlocks recorded for another Steam game", async () => {
    unlock(440, ["ACH_A", "ACH_B"]);

    const wrapper = await mountDetails(steamRom());

    expect(badge(wrapper)).toBe("0/3");
  });

  it("adds Steam and RetroAchievements sets into one badge", async () => {
    unlock(620, ["ACH_A", "ACH_B"]);

    const wrapper = await mountDetails(steamRom([achievement]));

    expect(badge(wrapper)).toBe("2/4");
  });
});

describe("GameDetails arcade tab", () => {
  it("offers the tab for a romset Arcade Database matched", async () => {
    const wrapper = await mountDetails(
      detailedRomFixture({
        arcadedb_id: "sf2ce",
        arcadedb_metadata: { emulation_status: "GOOD" },
      }),
      "arcade",
    );

    expect(tabIds(wrapper)).toContain("arcade");
    expect(wrapper.find('[data-test="panel-arcade"]').exists()).toBe(true);
  });

  it("hides the tab without a match", async () => {
    const wrapper = await mountDetails(detailedRomFixture(), "arcade");

    expect(tabIds(wrapper)).not.toContain("arcade");
    expect(wrapper.find('[data-test="panel-arcade"]').exists()).toBe(false);
  });
});
