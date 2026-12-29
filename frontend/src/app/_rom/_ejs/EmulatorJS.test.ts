import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import mitt from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h } from "vue";
import type { SnapshotSchema } from "@/__generated__";
import AssetPreview from "@/app/components/Player/AssetPreview.vue";
import {
  channelFixture,
  snapshotFixture,
  bankStateFixture,
} from "@/app/islands/snapshots/fixtures";
import type { DetailedRom } from "@/app/stores/roms";
import { propOf } from "@/app/test-utils/propOf";
import { createTestRouter } from "@/app/test-utils/router";
import type { Events } from "@/app/types/emitter";
import { saveFixture, stateFixture } from "@/app/utils/assets.fixtures";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import { RAlert, RSelect, RSegmentedControl } from "@/lib";
import EmulatorJS from "./EmulatorJS.page.vue";

const mocks = vi.hoisted(() => ({
  getRom: vi.fn(),
  /** What the platform's core map offers, which is what the setup panel lists
   *  and what the first core resolves from. */
  cores: [] as string[],
  route: { query: {} as Record<string, string> },
  getSnapshot: vi.fn(),
  snackbarError: vi.fn(),
  loadPlayerChunk: vi.fn<() => Promise<void>>(),
  loadScript: vi.fn(),
}));

vi.mock("@/app/_rom/_ejs/EmulatorJSPlayer.vue", async () => {
  await mocks.loadPlayerChunk();
  return {
    // Vue unwraps an async component's default export only from an ES module.
    __esModule: true,
    default: {
      name: "EmulatorJSPlayer",
      render: () => h("div", { id: "game" }),
    },
  };
});

vi.mock("@/app/_rom/Player/scriptLoader", () => ({
  isJsResource: () => Promise.resolve(true),
  loadScript: mocks.loadScript,
}));

vi.mock("@/app/_rom/_ejs/playerShaders", () => ({
  loadEmulatorJSShaders: () => Promise.resolve(),
}));

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRoute: () => mocks.route,
  onBeforeRouteLeave: vi.fn(),
}));

vi.mock("@/app/islands/snapshots/api", () => ({
  default: { getSnapshot: mocks.getSnapshot },
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${Object.values(params).join(",")}` : key,
  }),
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/app/services/api/firmware", () => ({
  default: { getFirmware: () => Promise.resolve({ data: [] }) },
}));

vi.mock("@/app/services/api/save", () => ({
  AUTOSAVE_SLOT: "autosave",
  SAVE_SLOT_MAX_LENGTH: 32,
}));

vi.mock("@/app/stores/config", () => ({
  default: () => ({
    config: { EJS_NETPLAY_ENABLED: false },
    getEJSDefaultCore: () => null,
    getEJSCoreOptions: () => ({}),
  }),
}));

vi.mock("@/app/stores/playing", async () => {
  const { ref } = await import("vue");
  return { default: () => ({ playing: ref(false) }) };
});
vi.mock(
  "@/app/islands/streaming/store",
  () => import("@/app/test-utils/streamingStore"),
);

vi.mock("@/app/utils", () => ({
  areThreadsRequiredForEJSCore: () => false,
  formatRelativeDate: (value: string) => value,
  getSupportedEJSCores: () => mocks.cores,
  FRONTEND_RESOURCES_PATH: "/assets/romm/resources",
}));

vi.mock("@/app/composables/useActivityPresence", () => ({
  useActivityPresence: () => ({
    start: vi.fn(),
    stopHeartbeat: vi.fn(),
    emitStop: vi.fn(),
    stop: vi.fn(),
  }),
}));

vi.mock("@/app/composables/useCoverArt", async () => {
  const { computed } = await import("vue");
  return {
    useCoverArt: () => ({
      style: computed(() => "cover_path"),
      coverUrl: computed(() => null),
      fallbackUrl: computed(() => null),
    }),
  };
});

vi.mock("@/app/composables/useFullscreenFallback", () => ({
  useFullscreenFallback: vi.fn(),
}));

vi.mock("@/app/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

vi.mock("@/lib/composables/useInputModality", async () => {
  const { ref } = await import("vue");
  return { useInputModality: () => ({ modality: ref("mouse") }) };
});

vi.mock("@/app/composables/usePlaySession", () => ({
  usePlaySession: () => ({ start: vi.fn(), flush: vi.fn() }),
}));

vi.mock("@/app/_rom/Player/usePlayerHero", async () => {
  const { computed, ref } = await import("vue");
  return {
    usePlayerHero: (rom: { value: DetailedRom | null }) => ({
      romId: 7,
      heroRom: ref(rom.value ?? ROM),
      title: computed(() => ROM.name),
      platformLabel: computed(() => "PlayStation 2"),
    }),
  };
});

vi.mock("@/app/composables/usePlayerNav", () => ({
  usePlayerNav: () => ({ backToRom: vi.fn(), backToPlatform: vi.fn() }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({
    success: vi.fn(),
    error: mocks.snackbarError,
    info: vi.fn(),
  }),
}));

vi.mock("@/app/composables/useStageActive", () => ({
  useStageActive: vi.fn(),
  usePlayingWhile: vi.fn(),
}));

vi.mock("@/app/composables/useUnloadGuard", () => ({
  useUnloadGuard: vi.fn(),
}));

const ROM = detailedRomFixture({
  id: 7,
  name: "Shadow of the Colossus",
  platform_id: 4,
  platform_slug: "ps2",
  has_file_on_disk: true,
  files: [],
  user_saves: [],
  user_screenshots: [],
});

// The launch flourish reaches into the cover, so the stub has to answer.
const GameCoverStub = defineComponent({
  setup(_, { expose }) {
    expose({ playLoad: () => 0 });
    return () => null;
  },
});

async function launchScreen(): Promise<VueWrapper> {
  const wrapper = mount(EmulatorJS, {
    shallow: true,
    global: {
      plugins: [createTestRouter()],
      renderStubDefaultSlot: true,
      stubs: { GameCover: GameCoverStub },
    },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  mocks.getRom.mockResolvedValue({ data: ROM });
  mocks.cores = [];
  mocks.route.query = {};
  mocks.getSnapshot.mockReset();
  mocks.snackbarError.mockReset();
});

function slotSelect(wrapper: VueWrapper) {
  return wrapper.find(".r-ejs__slot").findComponent(RSelect);
}

describe("EmulatorJS launch screen", () => {
  it("offers a single Play button", async () => {
    const wrapper = await launchScreen();
    const buttons = wrapper.findAll(".r-ejs__play");

    expect(buttons.map((btn) => btn.text())).toEqual(["play.play"]);
  });
});

describe("EmulatorJS launch screen, booting a snapshot", () => {
  const channel = channelFixture({
    id: "chan",
    label: "Hard mode",
    current_snapshot_id: 50,
  });
  const save = saveFixture({ id: 1911, channel_id: "chan" });
  const auto = stateFixture({ id: 7, emulator: "snes9x", core: "snes9x" });
  const zero = stateFixture({ id: 8, emulator: "snes9x", core: "snes9x" });
  const SNAPSHOT_ROM = detailedRomFixture({
    ...ROM,
    user_channels: [channel],
    user_saves: [save],
    user_states: [auto, zero],
  });

  function snapshot(over: Partial<SnapshotSchema> = {}): SnapshotSchema {
    return snapshotFixture({
      id: 30,
      channel_id: channel.id,
      states: {
        snes9x: {
          auto: bankStateFixture("a1b2", { id: 7 }),
          "0": bankStateFixture("c3d4", { id: 8 }),
        },
      },
      ...over,
    });
  }

  function previewed(wrapper: VueWrapper): unknown {
    return propOf(wrapper.findComponent(AssetPreview), "asset");
  }

  function alerts(wrapper: VueWrapper): unknown[] {
    return wrapper
      .findAllComponents(RAlert)
      .map((alert) => propOf(alert, "text"));
  }

  beforeEach(() => {
    mocks.getRom.mockResolvedValue({ data: SNAPSHOT_ROM });
    mocks.cores = ["snes9x"];
    mocks.route.query = { snapshot: "30" };
  });

  it("files a session booted from a state under the snapshot's channel", async () => {
    mocks.getSnapshot.mockResolvedValue({ data: snapshot() });
    mocks.getRom.mockResolvedValue({
      data: { ...SNAPSHOT_ROM, user_saves: [] },
    });

    const wrapper = await launchScreen();
    await wrapper
      .findComponent(RSegmentedControl)
      .vm.$emit("update:modelValue", "save");
    const slot = slotSelect(wrapper);

    expect(propOf(slot, "modelValue")).toEqual({
      kind: "existing",
      slot: "Hard mode",
    });
  });

  it("boots the snapshot's auto state over its raw save", async () => {
    mocks.getSnapshot.mockResolvedValue({ data: snapshot() });

    const wrapper = await launchScreen();

    expect(previewed(wrapper)).toEqual(auto);
  });

  it("boots the state the link names", async () => {
    mocks.route.query = { snapshot: "30", state: "8" };
    mocks.getSnapshot.mockResolvedValue({ data: snapshot() });

    const wrapper = await launchScreen();

    expect(previewed(wrapper)).toEqual(zero);
  });

  it("falls back to the save without a state this player runs", async () => {
    mocks.getSnapshot.mockResolvedValue({
      data: snapshot({ states: { bsnes: { auto: bankStateFixture("e5f6") } } }),
    });

    const wrapper = await launchScreen();

    expect(previewed(wrapper)).toEqual(save);
  });

  it("says saving rewinds the channel when the snapshot is not its current", async () => {
    mocks.getSnapshot.mockResolvedValue({ data: snapshot() });

    const wrapper = await launchScreen();

    expect(alerts(wrapper)).toContain("play.snapshot-rewinds:Hard mode");
  });

  it("refuses a snapshot from a channel that is not the user's", async () => {
    mocks.getSnapshot.mockResolvedValue({
      data: snapshot({
        channel_id: channelFixture({ id: "theirs" }).id,
      }),
    });

    await launchScreen();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.snapshot-unavailable",
    );
  });
});

describe("EmulatorJS window listeners", () => {
  it("drops the keyboard-lock listener when the player closes", async () => {
    const keyboard = { lock: vi.fn(), unlock: vi.fn() };
    Object.defineProperty(navigator, "keyboard", {
      value: keyboard,
      configurable: true,
    });
    try {
      const wrapper = await launchScreen();
      document.dispatchEvent(new Event("fullscreenchange"));
      expect(keyboard.unlock).toHaveBeenCalledOnce();

      wrapper.unmount();
      document.dispatchEvent(new Event("fullscreenchange"));
      expect(keyboard.unlock).toHaveBeenCalledOnce();
    } finally {
      Reflect.deleteProperty(navigator, "keyboard");
    }
  });
});

describe("EmulatorJS emitter listeners", () => {
  it("leaves no save or state listener behind when closed mid-load", async () => {
    const emitter = mitt<Events>();
    let resolveRom: (value: { data: DetailedRom }) => void = () => {};
    mocks.getRom.mockReturnValue(
      new Promise((resolve) => {
        resolveRom = resolve;
      }),
    );
    const wrapper = mount(EmulatorJS, {
      shallow: true,
      global: {
        plugins: [createTestRouter()],
        provide: { emitter },
        stubs: { GameCover: GameCoverStub },
      },
    });

    wrapper.unmount();
    resolveRom({ data: ROM });
    await flushPromises();

    expect(emitter.all.get("saveSelected") ?? []).toHaveLength(0);
    expect(emitter.all.get("stateSelected") ?? []).toHaveLength(0);
  });
});

describe("EmulatorJS boot", () => {
  async function play(): Promise<VueWrapper> {
    const wrapper = mount(EmulatorJS, {
      shallow: true,
      attachTo: document.body,
      global: {
        plugins: [createTestRouter()],
        renderStubDefaultSlot: true,
        stubs: {
          GameCover: GameCoverStub,
          Player: false,
          EmulatorJSPlayer: false,
        },
      },
    });
    await flushPromises();
    await wrapper.find(".r-ejs__play").trigger("click");
    await flushPromises();
    return wrapper;
  }

  beforeEach(() => {
    mocks.loadScript.mockReset();
    mocks.loadPlayerChunk.mockReset();
  });

  it("returns to the launch screen when the player fails to load", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});
    mocks.loadPlayerChunk.mockRejectedValue(new Error("offline"));

    const wrapper = await play();

    await vi.waitFor(() =>
      expect(wrapper.find(".r-ejs__play").exists()).toBe(true),
    );
    expect(mocks.loadScript).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("injects the loader only once the player has mounted", async () => {
    let arrive = () => {};
    mocks.loadPlayerChunk.mockReturnValue(
      new Promise<void>((resolve) => {
        arrive = resolve;
      }),
    );
    let gameWasMounted = false;
    mocks.loadScript.mockImplementation(() => {
      gameWasMounted = document.querySelector("#game") !== null;
      return Promise.resolve();
    });

    const wrapper = await play();
    expect(wrapper.find(".r-ejs__stage").exists()).toBe(true);
    expect(mocks.loadScript).not.toHaveBeenCalled();

    arrive();
    await vi.waitFor(() => expect(mocks.loadScript).toHaveBeenCalledOnce());
    expect(gameWasMounted).toBe(true);
    wrapper.unmount();
  });
});
