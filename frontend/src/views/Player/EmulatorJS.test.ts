import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import mitt from "mitt";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import type { SnapshotSchema } from "@/__generated__";
import AssetPreview from "@/components/Player/AssetPreview.vue";
import { useAppLaunch } from "@/composables/useAppLaunch";
import {
  channelFixture,
  snapshotFixture,
  bankStateFixture,
} from "@/islands/snapshots/fixtures";
import { RAlert, RButton, RSelect, RSegmentedControl } from "@/lib";
import type { DetailedRom } from "@/stores/roms";
import { propOf } from "@/test-utils/propOf";
import { createTestRouter } from "@/test-utils/router";
import type { Events } from "@/types/emitter";
import type {
  LaunchState,
  RommNativeBridge,
  SaveSyncOutcome,
} from "@/types/rommNative";
import { saveFixture, stateFixture } from "@/utils/assets.fixtures";
import { detailedRomFixture, romFileFixture } from "@/utils/rom.fixtures";
import EmulatorJS from "./EmulatorJS.vue";

const mocks = vi.hoisted(() => ({
  getRom: vi.fn(),
  getFirmware: vi.fn(),
  launch: vi.fn(),
  cancel: vi.fn(),
  canPlayEJS: true,
  canPlayNative: false,
  emulator: null as string | null,
  launching: false,
  launchState: null as LaunchState | null,
  /** What the platform's core map offers, which is what the setup panel lists
   *  and what the first core resolves from. */
  cores: [] as string[],
  /** Whether the shell takes the page's full-screen answer with it. */
  honoursFullscreen: false,
  /** Whether the shell takes the page's disc answer with it. */
  honoursDisc: false,
  // A box, like syncOutcome: the preference is a ref the view keeps, so a test
  // that flips it has to write through the same object.
  // Not reactive, but it has to pass for a ref where the template binds it.
  fullscreen: { __v_isRef: true, value: false },
  // A box rather than the value: the store's getter has to read something the
  // watcher can track, so the mock swaps this for a reactive object.
  syncOutcome: { value: null as SaveSyncOutcome | null },
  route: { query: {} as Record<string, string> },
  getSnapshot: vi.fn(),
  snackbarError: vi.fn(),
}));

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRoute: () => mocks.route,
  onBeforeRouteLeave: vi.fn(),
}));

vi.mock("@/islands/snapshots/api", () => ({
  default: { getSnapshot: mocks.getSnapshot },
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    // Rendered params matter to the progress readout, so they are kept.
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${Object.values(params).join(",")}` : key,
    // Read by the setup note, which joins the names of the controls a native
    // launch carries into one phrase.
    locale: { value: "en_US" },
  }),
}));

vi.mock("@/services/api/rom", () => ({ default: { getRom: mocks.getRom } }));

vi.mock("@/services/api/firmware", () => ({
  default: { getFirmware: mocks.getFirmware },
}));

vi.mock("@/services/api/save", () => ({
  AUTOSAVE_SLOT: "autosave",
  SAVE_SLOT_MAX_LENGTH: 32,
}));

vi.mock("@/stores/config", () => ({
  default: () => ({
    config: { EJS_NETPLAY_ENABLED: false },
    getEJSDefaultCore: () => null,
    getEJSCoreOptions: () => ({}),
  }),
}));

vi.mock("@/stores/playing", async () => {
  const { ref } = await import("vue");
  return { default: () => ({ playing: ref(false) }) };
});
vi.mock(
  "@/islands/streaming/store",
  () => import("@/test-utils/streamingStore"),
);

vi.mock("@/stores/native", async () => {
  const { reactive } = await import("vue");
  Object.assign(mocks, { syncOutcome: reactive(mocks.syncOutcome) });
  return {
    useNativeStore: () => ({
      isLaunching: () => mocks.launching,
      labelForPlatform: () => mocks.emulator,
      launchStateFor: () => mocks.launchState,
      syncFor: () => mocks.syncOutcome.value,
      honoursFullscreen: mocks.honoursFullscreen,
      honoursDisc: mocks.honoursDisc,
      launch: mocks.launch,
      cancel: mocks.cancel,
    }),
  };
});

vi.mock("@/utils", () => ({
  areThreadsRequiredForEJSCore: () => false,
  formatRelativeDate: (value: string) => value,
  getSupportedEJSCores: () => mocks.cores,
  FRONTEND_RESOURCES_PATH: "/assets/romm/resources",
}));

vi.mock("@/composables/useCanPlay", async () => {
  const { computed } = await import("vue");
  return {
    useCanPlay: () => ({
      canPlayEJS: computed(() => mocks.canPlayEJS),
      canPlayNative: computed(() => mocks.canPlayNative),
    }),
  };
});

vi.mock("@/composables/useActivityPresence", () => ({
  useActivityPresence: () => ({
    start: vi.fn(),
    stopHeartbeat: vi.fn(),
    emitStop: vi.fn(),
    stop: vi.fn(),
  }),
}));

vi.mock("@/composables/useCoverArt", async () => {
  const { computed } = await import("vue");
  return {
    useCoverArt: () => ({
      style: computed(() => "cover_path"),
      coverUrl: computed(() => null),
      fallbackUrl: computed(() => null),
    }),
  };
});

vi.mock("@/composables/useFullscreenFallback", () => ({
  useFullscreenFallback: vi.fn(),
}));

vi.mock("@/composables/useFullscreenPref", async () => {
  const { reactive } = await import("vue");
  Object.assign(mocks, { fullscreen: reactive(mocks.fullscreen) });
  return { useFullscreenPref: () => ({ fullscreenOnPlay: mocks.fullscreen }) };
});

vi.mock("@/composables/useInputModality", async () => {
  const { ref } = await import("vue");
  return { useInputModality: () => ({ modality: ref("mouse") }) };
});

vi.mock("@/composables/usePlaySession", () => ({
  usePlaySession: () => ({ start: vi.fn(), flush: vi.fn() }),
}));

vi.mock("@/composables/usePlayerHero", async () => {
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

vi.mock("@/composables/usePlayerNav", () => ({
  usePlayerNav: () => ({ backToRom: vi.fn(), backToPlatform: vi.fn() }),
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({
    success: vi.fn(),
    error: mocks.snackbarError,
    info: vi.fn(),
  }),
}));

vi.mock("@/composables/useStageActive", () => ({
  useStageActive: vi.fn(),
  usePlayingWhile: vi.fn(),
}));

vi.mock("@/composables/useUnloadGuard", () => ({ useUnloadGuard: vi.fn() }));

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

// Two discs, so the panel renders its disc selector and there is a pick to
// carry. Ids rather than names: a pick is a rom file's id.
const DISC_SET = detailedRomFixture({
  ...ROM,
  files: [
    romFileFixture({ id: 101, file_name: "Game (Disc 1).chd" }),
    romFileFixture({ id: 102, file_name: "Game (Disc 2).chd" }),
  ],
});

// A scraped bezel, which is what puts the panel's bezel switch on screen.
const BEZELED_ROM = detailedRomFixture({
  ...ROM,
  media_urls: { bezel: "/assets/romm/resources/roms/7/bezel/bezel.png" },
});

// One BIOS file for the platform, which is what puts the firmware picker on
// screen. Its contents do not matter: the panel lists what the server returns.
const FIRMWARE_SET = [{ id: 3, file_name: "scph1001.bin" }];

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

function playLabels(wrapper: VueWrapper): string[] {
  return wrapper.findAll(".r-ejs__play").map((btn) => btn.text());
}

function playDisabled(wrapper: VueWrapper): unknown[] {
  return wrapper
    .findAllComponents(RButton)
    .filter((btn) => btn.classes().includes("r-ejs__play"))
    .map((btn) => btn.props("disabled"));
}

function cancelBtn(wrapper: VueWrapper) {
  return wrapper
    .findAllComponents(RButton)
    .find((btn) => btn.classes().includes("r-ejs__native-cancel"));
}

function playIcons(wrapper: VueWrapper): unknown[] {
  return wrapper
    .findAllComponents(RButton)
    .filter((btn) => btn.classes().includes("r-ejs__play"))
    .map((btn) => btn.props("prependIcon"));
}

// One line per route, which is what the panel draws.
function noteLines(wrapper: VueWrapper): string[] {
  return wrapper.findAll(".r-ejs__setup-note").map((line) => line.text());
}

beforeEach(() => {
  mocks.getRom.mockResolvedValue({ data: ROM });
  mocks.getFirmware.mockResolvedValue({ data: [] });
  mocks.launch.mockResolvedValue(null);
  mocks.cancel.mockResolvedValue(true);
  mocks.canPlayEJS = true;
  mocks.canPlayNative = false;
  mocks.emulator = null;
  mocks.launching = false;
  mocks.launchState = null;
  mocks.syncOutcome.value = null;
  mocks.cores = [];
  mocks.honoursFullscreen = false;
  mocks.honoursDisc = false;
  mocks.fullscreen.value = false;
  mocks.route.query = {};
  mocks.getSnapshot.mockReset();
  mocks.snackbarError.mockReset();
});

describe("EmulatorJS launch screen: installed app", () => {
  const { enabled } = useAppLaunch();

  function appButton(wrapper: VueWrapper) {
    return wrapper
      .findAllComponents(RButton)
      .find((btn) => btn.text() === "play.play-native");
  }

  function appHref(wrapper: VueWrapper): unknown {
    return appButton(wrapper)?.props("href");
  }

  beforeEach(() => {
    enabled.value = true;
  });

  afterEach(() => {
    enabled.value = false;
    delete window.rommNative;
  });

  it("links to the rom when there is no save to resume", async () => {
    expect(appHref(await launchScreen())).toBe("romm://play/7");
  });

  it("carries the save the page resumes from", async () => {
    mocks.getRom.mockResolvedValue({
      data: detailedRomFixture({
        ...ROM,
        user_saves: [saveFixture({ id: 9 })],
      }),
    });
    expect(appHref(await launchScreen())).toBe("romm://play/7?save_id=9");
  });

  it("is absent inside the desktop shell and without the opt-in", async () => {
    window.rommNative = { launch: vi.fn() } as unknown as RommNativeBridge;
    expect(appHref(await launchScreen())).toBeUndefined();

    delete window.rommNative;
    enabled.value = false;
    expect(appHref(await launchScreen())).toBeUndefined();
  });

  describe("coming back from the app", () => {
    const opened = saveFixture({ id: 9, updated_at: "2026-01-01T00:00:00Z" });
    const uploaded = saveFixture({
      id: 12,
      updated_at: "2026-01-02T00:00:00Z",
    });

    async function returnWithUpload(open: boolean): Promise<unknown> {
      mocks.getRom.mockResolvedValue({
        data: detailedRomFixture({ ...ROM, user_saves: [opened] }),
      });
      const wrapper = await launchScreen();
      if (open) await appButton(wrapper)?.trigger("click");
      mocks.getRom.mockResolvedValue({
        data: detailedRomFixture({ ...ROM, user_saves: [opened, uploaded] }),
      });
      window.dispatchEvent(new Event("focus"));
      await flushPromises();
      return appHref(wrapper);
    }

    it("links to the save the app uploaded", async () => {
      expect(await returnWithUpload(true)).toBe("romm://play/7?save_id=12");
    });

    it("keeps the pick when the app was never opened", async () => {
      expect(await returnWithUpload(false)).toBe("romm://play/7?save_id=9");
    });
  });
});

describe("EmulatorJS launch screen — play routes", () => {
  it("offers only the in-browser route outside the desktop shell", async () => {
    expect(playLabels(await launchScreen())).toEqual(["play.play"]);
  });

  it("puts the native launch above the in-browser one, and names both", async () => {
    mocks.canPlayNative = true;
    mocks.emulator = "PCSX2";

    expect(playLabels(await launchScreen())).toEqual([
      "play.play-native-in:PCSX2",
      "play.play-in-browser",
    ]);
  });

  // The shell sends "RetroArch (snes9x)" / "PCSX2 (to install)"; the qualifier
  // does not fit beside the label and overflowed the button.
  it.each([
    ["RetroArch (snes9x)", "play.play-native-in:RetroArch"],
    ["PCSX2 (to install)", "play.play-native-in:PCSX2"],
    ["RetroArch (Flatpak)", "play.play-native-in:RetroArch"],
    ["PCSX2", "play.play-native-in:PCSX2"],
  ])("names %s on the button as %s", async (emulator, expected) => {
    mocks.canPlayNative = true;
    mocks.emulator = emulator;

    expect(playLabels(await launchScreen())[0]).toBe(expected);
  });

  it("falls back to an unnamed native label when no emulator resolves", async () => {
    mocks.canPlayNative = true;

    expect(playLabels(await launchScreen())[0]).toBe("play.play-native");
  });

  it("keeps the play glyph on the launch and marks the other for the browser", async () => {
    mocks.canPlayNative = true;

    expect(playIcons(await launchScreen())).toEqual(["mdi-play", "mdi-web"]);
  });

  it("leaves the play glyph on the lone in-browser button", async () => {
    expect(playIcons(await launchScreen())).toEqual(["mdi-play"]);
  });

  it("hands the rom to the shell when the native button is pressed", async () => {
    mocks.canPlayNative = true;
    const wrapper = await launchScreen();

    await wrapper.findAll(".r-ejs__play")[0]!.trigger("click");

    // No core map for the platform is no core to ask for, which leaves the
    // shell to resolve one from the candidates it is given.
    expect(mocks.launch).toHaveBeenCalledWith(ROM, {
      core: undefined,
      fullscreen: false,
      // A rom of one file has no disc to pick, and the default for one that
      // does is its first file rather than a set nobody asked for.
      disc: null,
    });
  });

  // The setup panel sits beside both buttons, so a choice made in it that only
  // reached one of them would be a panel that lies about half the page.
  it("sends the panel's core and full-screen answers with the launch", async () => {
    mocks.canPlayNative = true;
    mocks.cores = ["mgba", "vba_next"];
    mocks.fullscreen.value = true;
    const wrapper = await launchScreen();

    await wrapper.findAll(".r-ejs__play")[0]!.trigger("click");

    expect(mocks.launch).toHaveBeenCalledWith(ROM, {
      core: "mgba",
      fullscreen: true,
      disc: null,
    });
  });

  // Without this the shell fetches all four discs of a game the player picked
  // disc two of, and boots the playlist rather than the disc.
  it("sends the panel's disc answer with the launch", async () => {
    mocks.canPlayNative = true;
    mocks.getRom.mockResolvedValue({ data: DISC_SET });
    const wrapper = await launchScreen();

    const discs = wrapper
      .findAllComponents(RSelect)
      .filter((select) => propOf(select, "label") === "rom.file");
    await discs[0]!.setValue(102);
    await wrapper.findAll(".r-ejs__play")[0]!.trigger("click");

    expect(mocks.launch).toHaveBeenCalledWith(DISC_SET, {
      core: undefined,
      fullscreen: false,
      disc: 102,
    });
  });
});

describe("EmulatorJS launch screen — what the setup panel claims", () => {
  beforeEach(() => {
    mocks.canPlayNative = true;
    mocks.cores = ["mgba", "vba_next"];
  });

  it("names every control on screen that the shell takes with it", async () => {
    mocks.honoursFullscreen = true;
    mocks.honoursDisc = true;
    mocks.getRom.mockResolvedValue({ data: DISC_SET });

    const note = noteLines(await launchScreen());

    // In the order the panel renders them, which is the order they are read in.
    expect(note).toEqual([
      "play.native-applies:rom.file, common.core, and play.full-screen",
    ]);
  });

  it("claims only the core on a shell that cannot take the rest", async () => {
    expect(noteLines(await launchScreen())).toEqual([
      "play.native-applies:common.core",
    ]);
  });

  // A shell without disc-choice boots the set whole, so the selector above it
  // is the browser player's alone and the line must not claim it.
  it("leaves out a disc the shell would not honour", async () => {
    mocks.honoursDisc = false;
    mocks.getRom.mockResolvedValue({ data: DISC_SET });

    expect(noteLines(await launchScreen())).toEqual([
      "play.native-applies:common.core",
    ]);
  });

  it("says nothing about a route the page is not offering", async () => {
    mocks.canPlayNative = false;

    expect(noteLines(await launchScreen())).toEqual([]);
  });

  // The bug this guards: a note that only ever claimed what carries would leave
  // a panel of BIOS and bezel with no note at all, reading as fully shared.
  it("names the controls the shell leaves behind", async () => {
    mocks.cores = ["mgba"];
    mocks.getFirmware.mockResolvedValue({ data: FIRMWARE_SET });

    expect(noteLines(await launchScreen())).toEqual([
      "play.native-browser-only:common.firmware",
    ]);
  });

  it("names the bezel the browser player draws for itself", async () => {
    mocks.cores = ["mgba"];
    mocks.getRom.mockResolvedValue({ data: BEZELED_ROM });

    expect(noteLines(await launchScreen())).toEqual([
      "play.native-browser-only:play.show-bezel",
    ]);
  });

  // Two lines, not one run-on: the reader has to be able to tell which
  // controls stay with which route.
  it("says both halves, one line each, in the order the panel renders them", async () => {
    mocks.getFirmware.mockResolvedValue({ data: FIRMWARE_SET });
    mocks.getRom.mockResolvedValue({ data: BEZELED_ROM });

    expect(noteLines(await launchScreen())).toEqual([
      "play.native-applies:common.core",
      "play.native-browser-only:common.firmware and play.show-bezel",
    ]);
  });

  // Nothing on screen carries over and nothing on it is EmulatorJS' own: one
  // core, one file, the full-screen switch, and no bezel or BIOS to name.
  it("says nothing when the panel offers nothing to choose", async () => {
    mocks.cores = ["mgba"];

    expect(noteLines(await launchScreen())).toEqual([]);
  });
});

describe("EmulatorJS launch screen — a platform only the shell can run", () => {
  beforeEach(() => {
    mocks.canPlayEJS = false;
    mocks.canPlayNative = true;
  });

  it("drops everything EmulatorJS owns, leaving the native launch", async () => {
    const wrapper = await launchScreen();

    expect(playLabels(wrapper)).toEqual(["play.play-native"]);
    expect(wrapper.find(".r-ejs__resume").exists()).toBe(false);
    expect(wrapper.find(".r-ejs__setup").exists()).toBe(false);
    expect(wrapper.find(".r-ejs__brand").exists()).toBe(false);
  });
});

describe("EmulatorJS launch screen — a launch in flight", () => {
  beforeEach(() => {
    mocks.canPlayNative = true;
    mocks.launching = true;
  });

  it("reads the shell's progress off the button and offers a cancel", async () => {
    mocks.launchState = {
      romId: 7,
      status: "downloading",
      progress: 0.42,
    } as LaunchState;
    const wrapper = await launchScreen();

    expect(playLabels(wrapper)[0]).toBe("play.native-downloading:42");
    expect(wrapper.text()).toContain("play.native-cancel");
  });

  it("drops the qualifier from the emulator the shell is setting up", async () => {
    mocks.launchState = {
      romId: 7,
      status: "downloading",
      stage: "emulator",
      emulator: "RetroArch (snes9x)",
    } as LaunchState;

    expect(playLabels(await launchScreen())[0]).toBe(
      "play.native-preparing:RetroArch",
    );
  });

  it("names the stage the shell reports over the raw percentage", async () => {
    mocks.launchState = {
      romId: 7,
      status: "downloading",
      stage: "firmware",
      firmware: "scph5501.bin",
      progress: 0.1,
    } as LaunchState;

    expect(playLabels(await launchScreen())[0]).toBe(
      "play.native-fetching-firmware:scph5501.bin",
    );
  });

  // No percentage for either: whether anything moves is the server's answer,
  // and these are megabytes where the percentage is for gigabytes.
  it.each([
    ["save", "play.native-syncing-save"],
    ["state", "play.native-syncing-states"],
  ])("names the %s sync rather than counting bytes", async (stage, label) => {
    mocks.launchState = {
      romId: 7,
      status: "downloading",
      stage,
      progress: 0.1,
    } as LaunchState;

    expect(playLabels(await launchScreen())[0]).toBe(label);
  });

  // Booting a core here would run a second session for the same game while the
  // shell is still fetching it.
  it("closes the in-browser route while the shell is working", async () => {
    expect(playDisabled(await launchScreen())).toEqual([true, true]);
  });

  // The control stays on screen while the shell answers, so a second press
  // would ask twice and report twice.
  it("asks once however often the cancel is pressed", async () => {
    let release: () => void = () => {};
    mocks.cancel.mockImplementation(
      () =>
        new Promise<boolean>((resolve) => {
          release = () => resolve(true);
        }),
    );
    const wrapper = await launchScreen();
    const cancel = cancelBtn(wrapper);

    await cancel?.trigger("click");
    await cancel?.trigger("click");
    release();
    await flushPromises();

    expect(mocks.cancel).toHaveBeenCalledTimes(1);
  });

  it("asks the shell to abort when the cancel is pressed", async () => {
    const wrapper = await launchScreen();

    await cancelBtn(wrapper)?.trigger("click");

    expect(mocks.cancel).toHaveBeenCalledWith(7);
  });
});

// The shell moves saves on the server before the emulator starts and after it
// exits, so the list this page fetched on mount is stale once a launch is done.
describe("EmulatorJS launch screen — a save the shell moved", () => {
  function slotItems(wrapper: VueWrapper): unknown[] {
    const select = wrapper
      .findAllComponents(RSelect)
      .find((c) => propOf(c, "info") === "play.slot-tooltip");
    return select ? (propOf(select, "items") as unknown[]) : [];
  }

  // Not the call count: earlier wrappers' watchers are still live on the same
  // mock store, so one outcome re-reads every rom on screen.
  it("re-reads the rom once the shell reports what happened to the save", async () => {
    const wrapper = await launchScreen();
    expect(slotItems(wrapper)).toHaveLength(2);

    mocks.getRom.mockResolvedValue({
      data: { ...ROM, user_saves: [{ slot: "slots/2" }] },
    });
    mocks.syncOutcome.value = { action: "uploaded" };
    await flushPromises();

    expect(slotItems(wrapper)).toHaveLength(3);
  });

  // A pull changes nothing on the server, and it lands before the emulator
  // starts, when the panel behind the progress readout is still the user's.
  it("leaves the list and the choices alone for a pull", async () => {
    const wrapper = await launchScreen();
    const slot = wrapper
      .findAllComponents(RSelect)
      .find((c) => propOf(c, "info") === "play.slot-tooltip");
    await slot?.setValue({ kind: "existing", slot: "slots/2" });
    await flushPromises();

    mocks.getRom.mockResolvedValue({
      data: { ...ROM, user_saves: [{ slot: "slots/2" }] },
    });
    mocks.syncOutcome.value = { action: "downloaded" };
    await flushPromises();

    expect(slotItems(wrapper)).toHaveLength(2);
    expect(slot && propOf(slot, "modelValue")).toEqual({
      kind: "existing",
      slot: "slots/2",
    });
  });

  it("leaves the save list alone when the shell says nothing", async () => {
    const wrapper = await launchScreen();

    await flushPromises();

    expect(slotItems(wrapper)).toHaveLength(2);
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
    const slot = wrapper
      .findAllComponents(RSelect)
      .find((c) => propOf(c, "info") === "play.slot-tooltip");

    expect(slot && propOf(slot, "modelValue")).toEqual({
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

// An icon class the font does not define renders as an empty circle rather
// than failing, so the name alone is never evidence that a glyph exists.
describe("the native affordances' icons", () => {
  const MDI_CSS = readFileSync(
    "node_modules/@mdi/font/css/materialdesignicons.css",
    "utf8",
  );

  it.each([
    "mdi-play",
    "mdi-web",
    "mdi-loading",
    "mdi-spin",
    "mdi-close-circle-outline",
    "mdi-desktop-classic",
  ])("%s is a real class in the bundled font", (name) => {
    // Matched on the rule the font actually declares, not the bare name, or
    // "mdi-play" would be satisfied by "mdi-playlist-play".
    expect(MDI_CSS).toMatch(new RegExp(`\\.${name}::?before`));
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
