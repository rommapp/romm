import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick, type Slots, type VNodeChild } from "vue";
import type {
  RomFileSchema,
  SaveSchema,
  StateSchema,
  StreamStatePicksSchema,
} from "@/__generated__";
import AssetPreview from "@/components/Player/AssetPreview.vue";
import SaveDataPanel from "@/components/Player/SaveDataPanel.vue";
import AssetList from "@/components/shared/AssetList.vue";
import { RButton, RSelect, RSlider } from "@/lib";
import storeHeartbeat from "@/stores/heartbeat";
import type { DetailedRom } from "@/stores/roms";
import { propOf } from "@/test-utils/propOf";
import { saveFixture, stateFixture } from "@/utils/assets.fixtures";
import { ALL_DISCS } from "@/utils/playerDisc";
import { detailedRomFixture, romFileFixture } from "@/utils/rom.fixtures";
import Stream from "./Stream.vue";

const mocks = vi.hoisted(() => ({
  claimSession: vi.fn(),
  fetchConfig: vi.fn(() => Promise.resolve()),
  fetchStatePicks: vi.fn(),
  getRom: vi.fn(),
  fetchSessionStatus: vi.fn(),
  heartbeatSession: vi.fn(),
  joinSession: vi.fn(),
  releaseSession: vi.fn(),
  releaseSessionKeepalive: vi.fn(),
  saveAndExit: vi.fn(),
  saveAndExitKeepalive: vi.fn(),
  loadState: vi.fn(),
  saveState: vi.fn(),
  setVolume: vi.fn(),
  container: null as Record<string, unknown> | null,
  capabilities: {} as Record<string, unknown>,
  // Reactive once the store mock loads, so a test can turn streaming off.
  streamingOff: { value: false },
  presenceTick: null as (() => Promise<void>) | null,
  playSession: { start: vi.fn(), flush: vi.fn() },
  socketHandlers: {} as Record<string, (payload: unknown) => unknown>,
  query: {} as Record<string, string>,
  snackbar: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  t: vi.fn((key: string) => key),
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: mocks.t }),
}));

vi.mock("vue-router", () => ({
  onBeforeRouteLeave: vi.fn(),
  useRoute: () => ({ params: { rom: "3" }, query: mocks.query }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

vi.mock("@/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform" },
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/products/streaming/api", () => ({
  default: {
    fetchStatePicks: mocks.fetchStatePicks,
    loadState: mocks.loadState,
    saveState: mocks.saveState,
    setVolume: mocks.setVolume,
  },
  isMemoryCardImportDetail: () => false,
}));

vi.mock("@/stores/auth", () => ({
  default: () => ({ user: { id: 1 }, scopes: [] }),
}));

vi.mock("@/stores/playing", () => ({
  default: () => ({ setPlaying: vi.fn(), setStageActive: vi.fn() }),
}));

vi.mock("@/stores/roms", () => ({
  default: () => ({ getDetailedRom: () => null }),
}));

vi.mock("@/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => null }),
}));

vi.mock("@/products/streaming/store", async () => {
  const { ref } = await import("vue");
  mocks.streamingOff = ref(false);
  return {
    useStreamingStore: () => ({
      claimSession: mocks.claimSession,
      containerForPlatform: () =>
        mocks.streamingOff.value ? null : mocks.container,
      containerCapabilities: (container: unknown) =>
        container ? mocks.capabilities : {},
      emulatorLabel: (emulator: string) =>
        emulator === "duckstation" ? "DuckStation" : emulator,
      fetchConfig: mocks.fetchConfig,
      fetchSessionStatus: mocks.fetchSessionStatus,
      forgetJoinableSession: vi.fn(),
      heartbeatSession: mocks.heartbeatSession,
      joinSession: mocks.joinSession,
      releaseSession: mocks.releaseSession,
      releaseSessionKeepalive: mocks.releaseSessionKeepalive,
      saveAndExit: mocks.saveAndExit,
      saveAndExitKeepalive: mocks.saveAndExitKeepalive,
    }),
  };
});

vi.mock("@/composables/useActivityPresence", () => ({
  useActivityPresence: (_rom: unknown, tick: () => Promise<void>) => {
    mocks.presenceTick = tick;
    return {
      start: vi.fn(),
      stopHeartbeat: vi.fn(),
      emitStop: vi.fn(),
      stop: vi.fn(),
    };
  },
}));

vi.mock("@/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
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

vi.mock("@/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

vi.mock("@/composables/useMultiplayerPref", async () => {
  const { ref } = await import("vue");
  return { useMultiplayerPref: () => ({ multiplayerOnPlay: ref(false) }) };
});

vi.mock("@/composables/useInputModality", async () => {
  const { ref } = await import("vue");
  return { useInputModality: () => ({ modality: ref("mouse") }) };
});

vi.mock("@/composables/usePageTitle", () => ({ usePageTitle: vi.fn() }));

vi.mock("@/composables/usePlaySession", () => ({
  usePlaySession: () => mocks.playSession,
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => mocks.snackbar,
}));

vi.mock("@/composables/useSocketEvent", () => ({
  useSocketEvent: (event: string, handler: (payload: unknown) => unknown) => {
    mocks.socketHandlers[event] = handler;
  },
}));

vi.mock("@/composables/useStageActive", () => ({
  useStageActive: vi.fn(),
  usePlayingWhile: vi.fn(),
}));

vi.mock("@/composables/useUnloadGuard", () => ({
  useUnloadGuard: vi.fn(),
}));

/**
 * Renders nothing, or whichever slots `render` picks, and answers the methods
 * the view calls on the real child.
 */
function exposingStub(
  api: Record<string, unknown>,
  render: (slots: Slots) => VNodeChild = () => null,
) {
  return defineComponent({
    // A rendered slot is a fragment root, which has nowhere to put attrs.
    inheritAttrs: false,
    setup(_, { expose, slots }) {
      expose(api);
      return () => render(slots);
    },
  });
}

// The stage owns fullscreen, which the ended path leaves before anything else.
// It also renders the control bar the view fills in, where the state buttons live.
const StreamStageStub = exposingStub(
  {
    enterFullscreen: () => Promise.resolve(),
    leaveFullscreen: () => Promise.resolve(),
    focusStream: () => {},
    // Declines, as a cross-origin container does, so volume goes to the broker.
    postToStream: () => false,
  },
  (slots) => slots.bar?.({ isFullscreen: false, toggleFullscreen: () => {} }),
);

const GameCoverStub = exposingStub({ playLoad: () => 0 });

function save(
  id: number,
  file_name: string,
  overrides: Partial<SaveSchema> = {},
): SaveSchema {
  return saveFixture({
    id,
    file_name,
    emulator: "retroarch",
    rom_id: 3,
    created_at: `2026-09-14T0${id}:00:00`,
    updated_at: `2026-09-14T0${id}:00:00`,
    ...overrides,
  });
}

// Newest first, the order the launch screen sorts into.
const ARCHIVES = [
  save(3, "Pool [retroarch 2026-09-14 01-20-28].saves.zip"),
  save(2, "Pool [retroarch 2026-09-14 00-50-28].saves.zip"),
  save(1, "Pool [retroarch 2026-09-14 00-20-28].saves.zip"),
];

function romWith(
  saves: SaveSchema[],
  states: StateSchema[] = [],
  files: RomFileSchema[] = [],
): DetailedRom {
  return detailedRomFixture({
    id: 3,
    name: "Archer Maclean's 3D Pool (USA)",
    platform_slug: "gba",
    platform_display_name: "Game Boy Advance",
    fs_name: "Archer Maclean's 3D Pool (USA).gba",
    files,
    user_saves: saves,
    all_user_states: states.map((state) => ({ ...state, username: "admin" })),
    user_screenshots: [],
  });
}

async function launch(opts: {
  picker: boolean;
  saves?: SaveSchema[];
  states?: StateSchema[];
  liveStates?: boolean;
  imports?: ("save" | "state")[];
  // The backend's answer; every state is native unless a test says otherwise.
  picks?: StreamStatePicksSchema | Error | Promise<StreamStatePicksSchema>;
  files?: RomFileSchema[];
  heartbeatLoaded?: boolean;
}): Promise<VueWrapper> {
  storeHeartbeat().loaded = opts.heartbeatLoaded ?? true;
  mocks.container = {
    name: "WEBSTATION-DEV",
    emulator: "retroarch",
    protocol: "webstation",
    supports_save_picker: opts.picker,
    supports_live_states: opts.liveStates ?? true,
    import_kinds: opts.imports ?? [],
    supports_memory_cards: false,
    supports_multiplayer: false,
  };
  mocks.getRom.mockResolvedValue({
    data: romWith(opts.saves ?? ARCHIVES, opts.states, opts.files),
  });
  const ids = (opts.states ?? []).map((state) => state.id);
  const picks = opts.picks ?? { native: ids, pickable: ids };
  mocks.fetchStatePicks.mockImplementation(() =>
    picks instanceof Error
      ? Promise.reject(picks)
      : Promise.resolve(picks).then((data) => ({ data })),
  );
  const wrapper = mount(Stream, {
    shallow: true,
    global: {
      renderStubDefaultSlot: true,
      // The launch flourish calls into the cover before the claim, so this
      // one stub has to answer rather than be inert.
      stubs: { GameCover: GameCoverStub, StreamStage: StreamStageStub },
    },
  });
  await flushPromises();
  return wrapper;
}

function preview(wrapper: VueWrapper) {
  return wrapper
    .findAllComponents(AssetPreview)
    .find((p) => p.props("type") === "save");
}

function saveList(wrapper: VueWrapper) {
  return wrapper
    .findAllComponents(AssetList)
    .find((s) => s.props("type") === "save");
}

const CLAIM = {
  container: "WEBSTATION-DEV",
  claimed_at: "2026-09-17T10:00:00",
};

// Holds the claim's 202 until the test lands it.
function deferClaim(): (claim: typeof CLAIM) => void {
  let land = (_: typeof CLAIM) => {};
  mocks.claimSession.mockReturnValue(
    new Promise<typeof CLAIM>((resolve) => {
      land = resolve;
    }),
  );
  return land;
}

describe("Stream save picker", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  it("offers every archive, newest already picked", async () => {
    const wrapper = await launch({ picker: true });

    const list = saveList(wrapper);
    expect(list).toBeDefined();
    expect((list!.props("assets") as SaveSchema[]).map((s) => s.id)).toEqual([
      3, 2, 1,
    ]);
    expect(list!.props("selectedId")).toBe(3);
    expect((preview(wrapper)!.props("asset") as SaveSchema).id).toBe(3);
  });

  it("dates the rows by the timestamp it sorted them on", async () => {
    // The web player writes into its row, so updated_at is the last play.
    const wrapper = await launch({
      picker: true,
      saves: [
        save(1, "Pool [retroarch a].saves.zip", {
          updated_at: "2026-09-15T12:00:00",
        }),
        ...ARCHIVES.slice(0, 2),
      ],
    });

    expect((saveList(wrapper)!.props("assets") as SaveSchema[])[0]?.id).toBe(1);
    expect(saveList(wrapper)!.props("timestamp")).toBe("updated");
    expect(preview(wrapper)!.props("timestamp")).toBe("updated");
  });

  it("defaults to a bare .srm the web player wrote since the newest archive", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [
        save(0, "Pool.srm", { updated_at: "2026-09-15T00:00:00" }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    expect(saveList(wrapper)!.props("selectedId")).toBe(0);
  });

  it("reads an upper-case .ZIP as this emulator's archive", async () => {
    const wrapper = await launch({
      picker: false,
      saves: [save(4, "POOL.ZIP")],
    });

    expect(wrapper.findComponent(SaveDataPanel).props("save")?.id).toBe(4);
  });

  it("has no clear button: the claim always restores something", async () => {
    const wrapper = await launch({ picker: true });

    expect(preview(wrapper)!.props("clearable")).toBe(false);
  });

  it("keeps an older pick and sends it on the claim", async () => {
    const wrapper = await launch({ picker: true });

    await saveList(wrapper)!.vm.$emit("select", ARCHIVES[2]);
    expect(saveList(wrapper)!.props("selectedId")).toBe(1);
    expect((preview(wrapper)!.props("asset") as SaveSchema).id).toBe(1);

    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBe(1);
  });

  it("asks for the config afresh, so a broker that answered late still offers its imports", async () => {
    // The app-load copy said nothing imports, and there's no archive of
    // this emulator's own, so without the refetch the picker stays hidden.
    mocks.fetchConfig.mockImplementationOnce(() => {
      mocks.container = { ...mocks.container, import_kinds: ["save"] };
      return Promise.resolve();
    });
    const wrapper = await launch({
      picker: true,
      saves: [save(9, "Pool.srm", { emulator: "mgba" })],
    });

    expect(mocks.fetchConfig).toHaveBeenCalled();
    expect(
      (saveList(wrapper)!.props("assets") as SaveSchema[]).map((s) => s.id),
    ).toEqual([9]);
  });

  it("holds the picker until the fresh config lands", async () => {
    // Picks made off the app-load copy could vanish once the refetch says
    // what the broker imports, so nothing is offered before then.
    let answer!: () => void;
    mocks.fetchConfig.mockImplementationOnce(
      () => new Promise<void>((resolve) => (answer = resolve)),
    );
    const wrapper = await launch({ picker: true });

    expect(saveList(wrapper)).toBeUndefined();
    expect(wrapper.findComponent(SaveDataPanel).exists()).toBe(false);
    expect(wrapper.find(".r-stream__resume-loading").exists()).toBe(true);
    // Play would send the preselected state the player can't see yet.
    expect(wrapper.find(".r-stream__play").attributes("disabled")).toBe("true");

    answer();
    await flushPromises();

    expect(wrapper.find(".r-stream__resume-loading").exists()).toBe(false);
    expect(saveList(wrapper)).toBeDefined();
    expect(wrapper.find(".r-stream__play").attributes("disabled")).toBe(
      "false",
    );
  });

  it("includes bare (non-archive) save files where the broker imports saves", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [save(9, "Pool.srm"), ...ARCHIVES],
      imports: ["save"],
    });

    expect(
      (saveList(wrapper)!.props("assets") as SaveSchema[]).map((s) => s.id),
    ).toEqual([9, 3, 2, 1]);
  });

  it("defaults to a newer bare .srm where the broker imports saves", async () => {
    // A streaming exit or another device files the battery save bare.
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool [2026-09-14_09-00-00].srm", { emulator: "mgba" }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    expect(saveList(wrapper)!.props("selectedId")).toBe(9);
  });

  it("leaves an untouched default off the claim, so the backend can fall back", async () => {
    // Named, a bare .srm the broker then refused would boot with no save.
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool [2026-09-14_09-00-00].srm", { emulator: "mgba" }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    await wrapper.find(".r-stream__play").trigger("click");
    await flushPromises();
    expect(mocks.claimSession).toHaveBeenCalledOnce();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
  });

  it("skips a save whose file is missing when defaulting", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool.srm", { emulator: "mgba", missing_from_fs: true }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    expect(saveList(wrapper)!.props("selectedId")).toBe(3);
  });

  it("keeps the newer archive over an older bare .srm", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [...ARCHIVES, save(0, "Pool.srm")],
      imports: ["save"],
    });

    expect(saveList(wrapper)!.props("selectedId")).toBe(3);
  });

  it("reports a newer bare .srm where the container takes no pick", async () => {
    const wrapper = await launch({
      picker: false,
      saves: [save(9, "Pool.srm"), ...ARCHIVES],
      imports: ["save"],
    });

    expect(wrapper.findComponent(SaveDataPanel).props("save")?.id).toBe(9);
  });

  it("offers another emulator's archives too, still defaulting to this one's newest", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool [pcsx2 a].saves.zip", {
          emulator: "pcsx2",
          created_at: "2026-09-13T00:00:00",
          updated_at: "2026-09-13T00:00:00",
        }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    expect(
      (saveList(wrapper)!.props("assets") as SaveSchema[]).map((s) => s.id),
    ).toEqual([3, 2, 1, 9]);
    expect(saveList(wrapper)!.props("selectedId")).toBe(3);
  });

  it("hides another emulator's archives where the broker declares no save import", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool [pcsx2 a].saves.zip", { emulator: "pcsx2" }),
        ...ARCHIVES,
      ],
    });

    expect(
      (saveList(wrapper)!.props("assets") as SaveSchema[]).map((s) => s.id),
    ).toEqual([3, 2, 1]);
  });

  it("sends a foreign-emulator pick on the claim", async () => {
    const wrapper = await launch({
      picker: true,
      saves: [
        save(9, "Pool [pcsx2 a].saves.zip", {
          emulator: "pcsx2",
          created_at: "2026-09-13T00:00:00",
          updated_at: "2026-09-13T00:00:00",
        }),
        ...ARCHIVES,
      ],
      imports: ["save"],
    });

    await saveList(wrapper)!.vm.$emit(
      "select",
      save(9, "Pool [pcsx2 a].saves.zip", { emulator: "pcsx2" }),
    );
    expect(saveList(wrapper)!.props("selectedId")).toBe(9);

    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBe(9);
  });

  it("reports instead of offering where the emulator keeps its save tree", async () => {
    const wrapper = await launch({ picker: false });

    expect(saveList(wrapper)).toBeUndefined();
    expect(wrapper.findComponent(SaveDataPanel).exists()).toBe(true);
  });

  it("reports no archive where this emulator only wrote bare files", async () => {
    // An EmulatorJS save under the same emulator name: the broker restores
    // archives only, so naming it would promise a restore that never happens.
    const wrapper = await launch({
      picker: false,
      saves: [save(9, "Pool.srm")],
    });

    expect(wrapper.findComponent(SaveDataPanel).props("save")).toBeNull();
  });

  it("sends no pick where the container would not honour one", async () => {
    const wrapper = await launch({ picker: false });

    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
  });

  it("falls back to the newest when the picked archive is gone", async () => {
    const wrapper = await launch({ picker: true });
    const vm = wrapper.vm as unknown as { rom: unknown };

    await saveList(wrapper)!.vm.$emit("select", ARCHIVES[2]);
    expect(saveList(wrapper)!.props("selectedId")).toBe(1);

    // A rom refresh that no longer carries the archive the pick named.
    vm.rom = romWith(ARCHIVES.slice(0, 2));
    await flushPromises();

    expect(saveList(wrapper)!.props("selectedId")).toBe(3);
  });
});

type UserState = DetailedRom["all_user_states"][number];

type StreamVm = {
  onPlay: () => Promise<void>;
  performStop: () => Promise<void>;
  performSaveAndExit: () => Promise<void>;
  handleSaveState: () => Promise<void>;
  handleLoadState: () => Promise<void>;
  claimedAt: string | null;
  playerState: string;
  endedDialogOpen: boolean;
  exitDialogOpen: boolean;
  holdsClaim: boolean;
  containerHost: string;
  errorMessage: string;
  errorHint: string;
  playReady: boolean;
  rom: DetailedRom;
  pickableStates: UserState[];
  selectedState: UserState | null;
};

function vmOf(wrapper: VueWrapper): StreamVm {
  return wrapper.vm as unknown as StreamVm;
}

function endSession(notice: Record<string, unknown>): void {
  const handler = mocks.socketHandlers["streaming:session-ended"]!;
  expect(handler).toBeTypeOf("function");
  handler({
    ended_by: "admin",
    reason: null,
    claimed_at: CLAIM.claimed_at,
    ...notice,
  });
}

async function launchReady(
  payload: Record<string, unknown> = {},
): Promise<void> {
  const handler = mocks.socketHandlers["streaming:launch-ready"]!;
  expect(handler).toBeTypeOf("function");
  await handler({
    platform: "gba",
    ...CLAIM,
    host: "http://webstation-dev:8080",
    resume: null,
    ...payload,
  });
}

async function launchFailed(
  payload: Record<string, unknown> = {},
): Promise<void> {
  const handler = mocks.socketHandlers["streaming:launch-failed"]!;
  expect(handler).toBeTypeOf("function");
  await handler({
    platform: "gba",
    ...CLAIM,
    detail: "The broker refused the picked save or state",
    ...payload,
  });
}

const DISCS = [
  romFileFixture({ id: 101, file_name: "Pool (Disc 1).chd" }),
  romFileFixture({ id: 102, file_name: "Pool (Disc 2).chd" }),
];

function discSelect(wrapper: VueWrapper) {
  return wrapper
    .findAllComponents(RSelect)
    .find((s) => propOf(s, "prependInnerIcon") === "mdi-disc");
}

describe("Stream starting disc", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  it("offers no disc pick for a single-file game", async () => {
    const wrapper = await launch({ picker: false });

    expect(discSelect(wrapper)).toBeUndefined();
  });

  it("leaves the disc to the backend until one is picked", async () => {
    const wrapper = await launch({ picker: false, files: DISCS });

    expect(discSelect(wrapper)).toBeDefined();
    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect(mocks.claimSession.mock.calls[0]![6]).toBeUndefined();
  });

  it("sends the picked disc on the claim", async () => {
    const wrapper = await launch({ picker: false, files: DISCS });

    await discSelect(wrapper)!.vm.$emit("update:modelValue", 102);
    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect(mocks.claimSession.mock.calls[0]![6]).toBe(102);
  });

  it("offers no disc pick for a single disc sheet with its tracks", async () => {
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 201, file_name: "Pool.gdi" }),
        romFileFixture({ id: 202, file_name: "track01.bin" }),
        romFileFixture({ id: 203, file_name: "track02.raw" }),
      ],
    });

    expect(discSelect(wrapper)).toBeUndefined();
  });

  it("offers each disc sheet, not the tracks it points at", async () => {
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 201, file_name: "Pool (Disc 1).gdi" }),
        romFileFixture({ id: 202, file_name: "track01.bin" }),
        romFileFixture({ id: 203, file_name: "Pool (Disc 2).cue" }),
        romFileFixture({ id: 204, file_name: "Pool (Disc 2).img" }),
        romFileFixture({ id: 205, file_name: "Pool (Disc 3).chd" }),
      ],
    });

    const select = discSelect(wrapper);
    expect(select && propOf(select, "items")).toEqual([
      expect.objectContaining({ value: ALL_DISCS }),
      { title: "Pool (Disc 1).gdi", value: 201 },
      { title: "Pool (Disc 2).cue", value: 203 },
      { title: "Pool (Disc 3).chd", value: 205 },
    ]);
  });

  it("offers no patch as a disc", async () => {
    const heartbeat = storeHeartbeat();
    heartbeat.value = {
      ...heartbeat.value,
      ROM_PATCHER: { SUPPORTED_EXTENSIONS: [".ips"] },
    };
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 201, file_name: "Pool.cue" }),
        romFileFixture({ id: 202, file_name: "Pool.bin" }),
        romFileFixture({ id: 203, file_name: "Pool.ips" }),
      ],
    });

    expect(discSelect(wrapper)).toBeUndefined();
  });

  it("offers no disc pick before the first heartbeat", async () => {
    const wrapper = await launch({
      picker: false,
      heartbeatLoaded: false,
      files: [
        romFileFixture({ id: 201, file_name: "Pool (Disc 1).chd" }),
        romFileFixture({ id: 202, file_name: "Pool (Disc 2).chd" }),
      ],
    });

    expect(discSelect(wrapper)).toBeUndefined();
  });
});

describe("Stream disc swap", () => {
  const PLAYLIST_SET = [
    romFileFixture({ id: 301, file_name: "Pool (Disc 1).cue" }),
    romFileFixture({ id: 302, file_name: "Pool (Disc 1).bin" }),
    romFileFixture({ id: 303, file_name: "Pool (Disc 2).cue" }),
    romFileFixture({ id: 304, file_name: "Pool (Disc 2).bin" }),
    romFileFixture({ id: 305, file_name: "Pool.m3u" }),
    romFileFixture({
      id: 306,
      file_name: "Pool (Translated).chd",
      category: "translation",
    }),
  ];

  type DiscVm = { canSwapDisc: boolean; showManualDiscHint: boolean };

  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  afterEach(() => {
    mocks.capabilities = {};
  });

  it("swaps between the playlist's disc sheets", async () => {
    mocks.capabilities = { supportsDiscSwap: true };
    const wrapper = await launch({ picker: false, files: PLAYLIST_SET });

    expect((wrapper.vm as unknown as DiscVm).canSwapDisc).toBe(true);
  });

  it("offers no swap once a disc outside the playlist is picked to start", async () => {
    mocks.capabilities = { supportsDiscSwap: true };
    const wrapper = await launch({ picker: false, files: PLAYLIST_SET });

    await discSelect(wrapper)!.vm.$emit("update:modelValue", 306);
    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    expect((wrapper.vm as unknown as DiscVm).canSwapDisc).toBe(false);
  });

  it("keeps the swap the claim was sent with when the pick changes afterwards", async () => {
    mocks.capabilities = { supportsDiscSwap: true };
    const wrapper = await launch({ picker: false, files: PLAYLIST_SET });

    await (wrapper.vm as unknown as { onPlay: () => Promise<void> }).onPlay();
    await discSelect(wrapper)!.vm.$emit("update:modelValue", 306);
    expect((wrapper.vm as unknown as DiscVm).canSwapDisc).toBe(true);
  });

  it("offers no swap when only a variant ships the playlist", async () => {
    mocks.capabilities = { supportsDiscSwap: true };
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 301, file_name: "Pool (Disc 1).chd" }),
        romFileFixture({ id: 302, file_name: "Pool (Disc 2).chd" }),
        romFileFixture({ id: 303, file_name: "Hack.m3u", category: "hack" }),
      ],
    });

    expect((wrapper.vm as unknown as DiscVm).canSwapDisc).toBe(false);
  });

  it("gives no manual swap hint for a single disc sheet with its tracks", async () => {
    mocks.capabilities = { hasManualDiscSwap: true };
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 301, file_name: "Pool.cue" }),
        romFileFixture({ id: 302, file_name: "Pool (Track 1).bin" }),
        romFileFixture({ id: 303, file_name: "Pool (Track 2).bin" }),
      ],
    });

    expect((wrapper.vm as unknown as DiscVm).showManualDiscHint).toBe(false);
  });
});

describe("Stream session-ended notices", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  it("ends the game when the notice names the container it claimed", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    endSession({ platform: "gba", container: "WEBSTATION-DEV" });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("exited");
    expect(vmOf(wrapper).endedDialogOpen).toBe(true);
  });

  it("keeps playing when the notice names another container", async () => {
    // A pool serves one platform from several containers, so the player can
    // hold a second session the same room hears about.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    expect(vmOf(wrapper).playerState).toBe("playing");

    endSession({ platform: "gba", container: "WEBSTATION-DEV-2" });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(vmOf(wrapper).endedDialogOpen).toBe(false);
  });

  it("keeps launching when an admin's own desktop ends", async () => {
    // The 202 has not landed, so the container is not known yet and the
    // desktop flag is all that tells the two claims apart.
    const claimed = deferClaim();
    const wrapper = await launch({ picker: false });
    const playing = vmOf(wrapper).onPlay();
    await flushPromises();

    endSession({
      platform: "gba",
      container: "WEBSTATION-DEV-2",
      desktop: true,
    });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("loading");
    claimed(CLAIM);
    await playing;
  });

  it("keeps playing when the notice names a claim this one replaced", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    endSession({
      platform: "gba",
      container: CLAIM.container,
      claimed_at: "2026-09-17T09:55:00",
    });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(vmOf(wrapper).endedDialogOpen).toBe(false);
  });

  it("ends the launch when its own claim ended before the 202 landed", async () => {
    const claimed = deferClaim();
    const wrapper = await launch({ picker: false });
    const playing = vmOf(wrapper).onPlay();
    await flushPromises();

    endSession({ platform: "gba", container: CLAIM.container });
    claimed(CLAIM);
    await playing;
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("exited");
    expect(vmOf(wrapper).endedDialogOpen).toBe(true);
  });

  it("keeps launching when the container's last claim ends before the 202", async () => {
    const claimed = deferClaim();
    const wrapper = await launch({ picker: false });
    const playing = vmOf(wrapper).onPlay();
    await flushPromises();

    endSession({
      platform: "gba",
      container: CLAIM.container,
      claimed_at: "2026-09-17T09:55:00",
    });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("loading");
    claimed(CLAIM);
    await playing;
  });
});

describe("Stream exit chord", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  it("opens the exit dialog from the pad's exit chord", async () => {
    // B is muted with the rest of the pad, so the chord is the pad's way out.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    expect(vmOf(wrapper).playerState).toBe("playing");

    window.dispatchEvent(new Event("gamepad:exitchord"));
    await flushPromises();

    expect(vmOf(wrapper).exitDialogOpen).toBe(true);
  });
});

describe("Stream claim hygiene", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
    mocks.releaseSession.mockResolvedValue(true);
  });

  it("names the claim it holds when it releases", async () => {
    // An unnamed release reaches whatever the platform is running, which after
    // a takeover is somebody else's session.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    wrapper.unmount();

    expect(mocks.releaseSession).toHaveBeenCalledWith(
      "gba",
      false,
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("releases nothing on unmount once the session ended elsewhere", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    endSession({ platform: "gba", container: CLAIM.container });
    await flushPromises();
    wrapper.unmount();

    expect(vmOf(wrapper).holdsClaim).toBe(false);
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("hands the container back once when the game comes up after the exit", async () => {
    const wrapper = await launch({ picker: false });
    const vm = vmOf(wrapper);
    await vm.onPlay();
    vm.playerState = "exited";

    await launchReady();
    await flushPromises();
    wrapper.unmount();

    expect(mocks.releaseSession).toHaveBeenCalledTimes(1);
    expect(mocks.releaseSession).toHaveBeenCalledWith(
      "gba",
      false,
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("hands the container back when the claim lands after the player left", async () => {
    // Leaving mid-claim unmounts the view, so no socket or unmount path is left
    // to release what the 202 then grants.
    const claimed = deferClaim();
    const wrapper = await launch({ picker: false });
    const playing = vmOf(wrapper).onPlay();
    await flushPromises();
    await vmOf(wrapper).performStop();
    wrapper.unmount();

    claimed(CLAIM);
    await playing;
    await flushPromises();

    expect(mocks.releaseSession).toHaveBeenCalledWith(
      "gba",
      false,
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("names the claim it saves when it leaves a running game", async () => {
    mocks.saveAndExit.mockResolvedValue({ released: true, saved: true });
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    wrapper.unmount();

    const [platform, , wait, container, claimedAt] =
      mocks.saveAndExit.mock.calls[0]!;
    expect([platform, wait, container, claimedAt]).toEqual([
      "gba",
      false,
      CLAIM.container,
      CLAIM.claimed_at,
    ]);
  });

  it("names the claim it saves when the tab closes on a running game", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    window.dispatchEvent(new Event("pagehide"));

    const [platform, , container, claimedAt] =
      mocks.saveAndExitKeepalive.mock.calls[0]!;
    expect([platform, container, claimedAt]).toEqual([
      "gba",
      CLAIM.container,
      CLAIM.claimed_at,
    ]);
  });

  it("names the claim it saves on Save & Exit", async () => {
    mocks.saveAndExit.mockResolvedValue({ released: true, saved: true });
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    await vmOf(wrapper).performSaveAndExit();

    const [platform, , wait, container, claimedAt] =
      mocks.saveAndExit.mock.calls[0]!;
    expect([platform, wait, container, claimedAt]).toEqual([
      "gba",
      true,
      CLAIM.container,
      CLAIM.claimed_at,
    ]);
  });

  it("names the claim it releases when Save & Exit fails", async () => {
    mocks.saveAndExit.mockResolvedValue({ released: false, saved: false });
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    await vmOf(wrapper).performSaveAndExit();

    expect(mocks.releaseSession).toHaveBeenCalledWith(
      "gba",
      true,
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("names the claim it releases on Stop", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    await vmOf(wrapper).performStop();

    expect(mocks.releaseSession).toHaveBeenCalledWith(
      "gba",
      false,
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("names the claim it saves and loads states on", async () => {
    // A tab that missed its takeover would otherwise drive the claim that
    // replaced it.
    mocks.saveState.mockResolvedValue(null);
    mocks.loadState.mockResolvedValue(null);
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();

    await vmOf(wrapper).handleSaveState();
    await vmOf(wrapper).handleLoadState();

    const claim = [CLAIM.container, CLAIM.claimed_at];
    expect(mocks.saveState.mock.calls[0]?.slice(2)).toEqual(claim);
    expect(mocks.loadState.mock.calls[0]?.slice(2)).toEqual(claim);
  });

  it("names the claim it releases when the tab closes while loading", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    window.dispatchEvent(new Event("pagehide"));

    expect(mocks.releaseSessionKeepalive).toHaveBeenCalledWith(
      "gba",
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });

  it("names the claim on the heartbeat", async () => {
    // The heartbeat restamps whatever the platform is running otherwise, which
    // keeps another player's session alive and lets this one go stale.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.heartbeatSession.mockResolvedValue(null);

    await mocks.presenceTick?.();

    expect(mocks.heartbeatSession).toHaveBeenCalledWith(
      "gba",
      CLAIM.container,
      CLAIM.claimed_at,
    );
  });
});

describe("Stream state controls", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
    mocks.capabilities = { maxSlots: 0, hasAutosave: true, autosaveSlot: 10 };
  });

  afterEach(() => {
    mocks.capabilities = {};
    mocks.streamingOff.value = false;
  });

  async function barIcons(liveStates: boolean): Promise<unknown[]> {
    const wrapper = await launch({ picker: false, liveStates });
    await vmOf(wrapper).onPlay();
    await launchReady();
    await flushPromises();
    return wrapper.findAllComponents(RButton).map((b) => b.props("icon"));
  }

  it("offers Save and Load where the broker takes a state mid-game", async () => {
    const icons = await barIcons(true);
    expect(icons).toContain("mdi-content-save-outline");
    expect(icons).toContain("mdi-restore");
  });

  it("keeps the controls when streaming is revoked mid-game", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    mocks.streamingOff.value = true;
    await flushPromises();

    const icons = wrapper
      .findAllComponents(RButton)
      .map((b) => b.props("icon"));
    expect(icons).toContain("mdi-content-save-outline");
    expect(icons).toContain("mdi-restore");
  });

  it("offers neither where the emulator writes its state only on exit", async () => {
    // DuckStation and RPCS3 keep an autosave slot for their state library,
    // so that slot alone must not bring the buttons back.
    const icons = await barIcons(false);
    expect(icons).not.toContain("mdi-content-save-outline");
    expect(icons).not.toContain("mdi-restore");
    expect(icons).toContain("mdi-content-save-move-outline");
  });
});

// The heartbeat only runs once the game is on screen, so while loading the
// status poll is what can find it; a tab coming back to the front runs one.
async function pollStatus(): Promise<void> {
  document.dispatchEvent(new Event("visibilitychange"));
  await flushPromises();
}

describe("Stream launch recovery", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  it("warns when the broker booted an untested core", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchReady({ core: "bsnes", core_tier: "untested" });
    await flushPromises();

    expect(mocks.snackbar.warning).toHaveBeenCalledWith("play.core-untested");
    expect(mocks.t).toHaveBeenCalledWith("play.core-untested", {
      core: "bsnes",
    });
    expect(vmOf(wrapper).playerState).toBe("playing");
  });

  it("warns when the broker booted a known-broken core", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchReady({ core: "bsnes", core_tier: "blocked" });
    await flushPromises();

    expect(mocks.snackbar.warning).toHaveBeenCalledWith("play.core-blocked");
    expect(mocks.t).toHaveBeenCalledWith("play.core-blocked", {
      core: "bsnes",
    });
  });

  it("says nothing about a default or vetted core", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchReady({ core: "bsnes", core_tier: "vetted" });
    await flushPromises();

    expect(mocks.snackbar.warning).not.toHaveBeenCalled();
  });

  it("enters the stream when the poll finds the game already up", async () => {
    // launch-ready is pushed once, so a socket that dropped during the launch
    // left the tab loading over a game that was running.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: "http://webstation-dev:8080/room/x",
    });

    await pollStatus();

    // With one container per platform a re-claim lands on the same container,
    // so only the stamp keeps the poll from answering with another tab's claim.
    expect(mocks.fetchSessionStatus).toHaveBeenCalledExactlyOnceWith(
      "gba",
      CLAIM.claimed_at,
    );
    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(vmOf(wrapper).containerHost).toBe(
      "http://webstation-dev:8080/room/x",
    );
  });

  it("warns of the core when the poll finds the game already up", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: "http://webstation-dev:8080/room/x",
      core: "bsnes",
      core_tier: "untested",
    });

    await pollStatus();

    expect(mocks.snackbar.warning).toHaveBeenCalledExactlyOnceWith(
      "play.core-untested",
    );
    expect(mocks.t).toHaveBeenCalledWith("play.core-untested", {
      core: "bsnes",
    });
  });

  it("leaves the claim holder's play session to the backend", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(mocks.playSession.start).not.toHaveBeenCalled();
  });

  it("warns of the core once when launch-ready follows the poll", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: "http://webstation-dev:8080/room/x",
      core: "bsnes",
      core_tier: "blocked",
    });
    await pollStatus();

    await launchReady({ core: "bsnes", core_tier: "blocked" });
    await flushPromises();

    expect(mocks.snackbar.warning).toHaveBeenCalledExactlyOnceWith(
      "play.core-blocked",
    );
  });

  it("leaves a stream the poll entered alone when launch-ready follows", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: "http://webstation-dev:8080/room/x",
    });
    await pollStatus();

    await launchReady({ host: "http://webstation-dev:8080/room/other" });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(vmOf(wrapper).containerHost).toBe(
      "http://webstation-dev:8080/room/x",
    );
  });

  it("keeps waiting when the launch-ready is for a claim that replaced its own", async () => {
    // Tab A missed its launch-failed, and tab B re-claimed the same container.
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchReady({ claimed_at: "2026-09-17T10:05:00" });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("loading");
    expect(vmOf(wrapper).containerHost).toBe("");
  });

  it("keeps waiting when the poll answers before the claim does", async () => {
    // Without the 202's stamp the poll reports any session the player holds on
    // the platform, which can be another tab's.
    const claimed = deferClaim();
    const wrapper = await launch({ picker: false });
    const playing = vmOf(wrapper).onPlay();
    await flushPromises();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: "http://webstation-dev:8080/room/y",
    });

    await pollStatus();

    expect(mocks.fetchSessionStatus).not.toHaveBeenCalled();
    expect(vmOf(wrapper).playerState).toBe("loading");
    expect(vmOf(wrapper).containerHost).toBe("");
    claimed(CLAIM);
    await playing;
  });

  it("ignores a poll that answers for the claim this tab has since replaced", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    let answer = (_: unknown) => {};
    mocks.fetchSessionStatus.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );

    await pollStatus();
    vmOf(wrapper).claimedAt = "2026-09-17T10:05:00";
    answer({ status: "ended", platform: "gba" });
    await flushPromises();

    expect(vmOf(wrapper).playerState).toBe("playing");
  });

  it("keeps waiting while the launch has no room yet", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "active",
      platform: "gba",
      host: null,
    });

    await pollStatus();

    expect(vmOf(wrapper).playerState).toBe("loading");
  });

  it("shows the generic error and the flattened detail when there are no refusals", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchFailed({ detail: "The container could not start the game" });

    expect(vmOf(wrapper).playerState).toBe("error");
    expect(vmOf(wrapper).errorMessage).toBe("play.stream-error-generic");
    expect(vmOf(wrapper).errorHint).toBe(
      "The container could not start the game",
    );
  });

  it("builds the hint from structured refusals instead of the flattened detail", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchFailed({
      detail: "shape_mismatch",
      refusals: [
        {
          reason: "shape_mismatch",
          member: ".import/save/Game.mcr",
          expected: "folder",
          detail: null,
          suggest_emulator: "duckstation",
          docs: null,
        },
      ],
      refusals_truncated: 2,
    });

    expect(vmOf(wrapper).playerState).toBe("error");
    expect(vmOf(wrapper).errorMessage).toBe("play.stream-error-import-refused");
    expect(vmOf(wrapper).errorHint).toBe(
      "DuckStation (play.import-refusals-truncated)",
    );
  });

  it("skips the truncated-count suffix when nothing was truncated", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    await launchFailed({
      refusals: [
        {
          reason: "shape_mismatch",
          member: ".import/save/Game.mcr",
          expected: "folder",
          detail: null,
          suggest_emulator: null,
          docs: null,
        },
      ],
      refusals_truncated: 0,
    });

    expect(vmOf(wrapper).errorHint).toBe("shape_mismatch");
  });

  it("names each refusal reason once however many members share it", async () => {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();

    const refusal = (member: string, reason: string) => ({
      reason,
      member,
      expected: null,
      detail: null,
      suggest_emulator: null,
      docs: null,
    });
    await launchFailed({
      refusals: [
        refusal(".import/save/a.bin", "unrecognised_layout"),
        refusal(".import/save/b.bin", "unrecognised_layout"),
        refusal(".import/save/c.bin", "too_large"),
      ],
      refusals_truncated: 0,
    });

    expect(vmOf(wrapper).errorHint).toBe("unrecognised_layout, too_large");
  });
});

describe("Stream join", () => {
  beforeEach(() => {
    mocks.joinSession.mockResolvedValue({ host: "http://box:3000/room/x" });
    mocks.query = { join: "1", container: "http://box:8000" };
  });

  afterEach(() => {
    mocks.query = {};
  });

  it("joins the session on the container the game page named", async () => {
    // A pool has several sessions on one platform, so without the container
    // the join lands on whichever the backend walks to first.
    const wrapper = await launch({ picker: false });
    await flushPromises();

    expect(mocks.joinSession).toHaveBeenCalledWith("gba", "http://box:8000");
    expect(vmOf(wrapper).playerState).toBe("playing");
  });

  it("joins without one when the page had no container to name", async () => {
    mocks.query = { join: "1" };
    await launch({ picker: false });
    await flushPromises();

    expect(mocks.joinSession).toHaveBeenCalledWith("gba", undefined);
  });

  it("times the joiner's play session once the stream runs", async () => {
    await launch({ picker: false });
    await flushPromises();

    expect(mocks.playSession.start).toHaveBeenCalledOnce();
    expect(mocks.playSession.start).toHaveBeenCalledWith(
      expect.objectContaining({ id: 3 }),
    );
  });
});

describe("Stream state picker", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  const STATES = [
    stateFixture({ id: 7, emulator: "retroarch" }),
    stateFixture({ id: 6, emulator: "duckstation" }),
    stateFixture({ id: 5, emulator: "retroarch" }),
  ];

  function pickableStateIds(wrapper: VueWrapper): number[] {
    return vmOf(wrapper).pickableStates.map((s) => s.id);
  }

  function selectedStateId(wrapper: VueWrapper): number | undefined {
    return vmOf(wrapper).selectedState?.id;
  }

  it("asks the backend which of the rom's states to offer", async () => {
    await launch({ picker: false, states: STATES });

    expect(mocks.fetchStatePicks).toHaveBeenCalledWith(3);
  });

  it("offers the picked states in the rom's newest-first order", async () => {
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: { native: [5], pickable: [5, 6] },
    });

    expect(pickableStateIds(wrapper)).toEqual([6, 5]);
  });

  it("preselects the newest native state, not a newer import", async () => {
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: { native: [5], pickable: [6, 5] },
    });

    expect(selectedStateId(wrapper)).toBe(5);
  });

  it("offers nothing when the backend can't say", async () => {
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: new Error("offline"),
    });

    expect(pickableStateIds(wrapper)).toEqual([]);
    expect(selectedStateId(wrapper)).toBeUndefined();
  });

  it("keeps the pick when a refresh of the picks fails", async () => {
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: { native: [7, 5], pickable: [7, 6, 5] },
    });
    const vm = vmOf(wrapper);
    vm.selectedState = vm.rom.all_user_states[2]!;
    mocks.fetchStatePicks.mockRejectedValue(new Error("offline"));

    vm.rom = {
      ...vm.rom,
      all_user_states: vm.rom.all_user_states.filter((s) => s.id !== 6),
    };
    await flushPromises();

    expect(mocks.fetchStatePicks).toHaveBeenCalledTimes(2);
    expect(pickableStateIds(wrapper)).toEqual([7, 5]);
    expect(selectedStateId(wrapper)).toBe(5);
  });

  it("holds Play until the picks answer", async () => {
    let answer!: (picks: StreamStatePicksSchema) => void;
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: new Promise((resolve) => (answer = resolve)),
    });
    expect(vmOf(wrapper).playReady).toBe(false);

    answer({ native: [5], pickable: [5] });
    await flushPromises();

    expect(vmOf(wrapper).playReady).toBe(true);
    expect(selectedStateId(wrapper)).toBe(5);
  });

  it("frees Play when the picks fail", async () => {
    const wrapper = await launch({
      picker: false,
      states: STATES,
      picks: new Error("offline"),
    });

    expect(vmOf(wrapper).playReady).toBe(true);
    expect(selectedStateId(wrapper)).toBeUndefined();
  });

  it("asks again only when the answer could change", async () => {
    const wrapper = await launch({ picker: false, states: STATES });
    const vm = vmOf(wrapper);

    vm.rom = { ...vm.rom, all_user_states: [...vm.rom.all_user_states] };
    await flushPromises();

    expect(mocks.fetchStatePicks).toHaveBeenCalledOnce();
  });

  it("asks again when a state is renamed", async () => {
    const wrapper = await launch({ picker: false, states: STATES });
    const vm = vmOf(wrapper);

    vm.rom = {
      ...vm.rom,
      all_user_states: vm.rom.all_user_states.map((s) =>
        s.id === 5 ? { ...s, file_name: "game.state100" } : s,
      ),
    };
    await flushPromises();

    expect(mocks.fetchStatePicks).toHaveBeenCalledTimes(2);
  });
});

describe("Stream volume over the broker", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    mocks.setVolume.mockResolvedValue({});
  });

  // The volume slider sits in the bar, which a running game puts on screen.
  async function play(): Promise<VueWrapper> {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    await flushPromises();
    return wrapper;
  }

  async function slide(wrapper: VueWrapper, ...levels: number[]) {
    const slider = wrapper.getComponent(RSlider);
    for (const level of levels) {
      slider.vm.$emit("update:modelValue", level);
      await nextTick();
    }
  }

  it("hands the broker a volume only once it settles", async () => {
    const wrapper = await play();

    await slide(wrapper, 40, 30);
    await vi.advanceTimersByTimeAsync(149);
    expect(mocks.setVolume).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(mocks.setVolume).toHaveBeenCalledOnce();
    expect(mocks.setVolume.mock.calls[0]![1]).toBe(30);
  });

  it("drops a volume still settling when the view unmounts", async () => {
    const wrapper = await play();

    await slide(wrapper, 40);
    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(1000);

    expect(mocks.setVolume).not.toHaveBeenCalled();
  });
});
