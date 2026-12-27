import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick, type Slots, type VNodeChild } from "vue";
import type {
  ChannelSchema,
  RomFileSchema,
  SaveSchema,
  SessionStatusSchema,
  StateSchema,
  StreamStatePicksSchema,
} from "@/__generated__";
import AssetPreview from "@/app/components/Player/AssetPreview.vue";
import SaveDataPanel from "@/app/components/Player/SaveDataPanel.vue";
import AssetList from "@/app/components/shared/AssetList.vue";
import {
  channelFixture,
  snapshotFixture,
} from "@/app/islands/snapshots/fixtures";
import GameSwapDialog from "@/app/islands/streaming/components/GameSwapDialog.vue";
import StreamSavePicker from "@/app/islands/streaming/components/StreamSavePicker.vue";
import storeHeartbeat from "@/app/stores/heartbeat";
import type { DetailedRom } from "@/app/stores/roms";
import { propOf } from "@/app/test-utils/propOf";
import { saveFixture, stateFixture } from "@/app/utils/assets.fixtures";
import { ALL_DISCS } from "@/app/utils/playerDisc";
import { detailedRomFixture, romFileFixture } from "@/app/utils/rom.fixtures";
import { RButton, RSelect, RSlider } from "@/lib";
import Stream from "./Stream.vue";

const mocks = vi.hoisted(() => ({
  leaveFullscreen: vi.fn(() => Promise.resolve()),
  claimSession: vi.fn(),
  fetchConfig: vi.fn(() => Promise.resolve()),
  fetchStatePicks: vi.fn(),
  getRom: vi.fn(),
  getSnapshot: vi.fn(),
  fetchSessionStatus: vi.fn(),
  heartbeatSession: vi.fn(),
  joinSession: vi.fn(),
  releaseSession: vi.fn(),
  releaseSessionKeepalive: vi.fn(),
  saveAndExit: vi.fn(),
  saveAndExitKeepalive: vi.fn(),
  loadState: vi.fn(),
  saveState: vi.fn(),
  swapGame: vi.fn(),
  setVolume: vi.fn(),
  container: null as Record<string, unknown> | null,
  capabilities: {} as Record<string, unknown>,
  // Reactive once the store mock loads, so a test can turn streaming off.
  streamingOff: { value: false },
  presenceTick: null as (() => Promise<void>) | null,
  presenceRom: null as (() => number | undefined) | null,
  playSession: { start: vi.fn(), flush: vi.fn() },
  socketHandlers: {} as Record<string, (payload: unknown) => unknown>,
  query: {} as Record<string, string>,
  snackbar: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  t: vi.fn((key: string) => key),
  router: {
    push: vi.fn(),
    replace: vi.fn(),
    resolve: vi.fn((loc: { params: { rom: number } }) => ({
      fullPath: `/rom/${loc.params.rom}/stream`,
      params: loc.params,
    })),
  },
  route: { params: { rom: "3" }, query: {} } as {
    params: { rom: string };
    query: Record<string, string>;
  },
  leaveGuard: null as ((to: unknown) => unknown) | null,
  containers: null as Record<string, Record<string, unknown> | null> | null,
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: mocks.t }),
}));

vi.mock("vue-router", async () => {
  const { reactive } = await import("vue");
  // Reactive, so a replace to the swapped-in game moves what the view reads.
  mocks.route = reactive({ params: { rom: "3" }, query: {} });
  mocks.router.replace.mockImplementation(
    (loc: { params?: { rom: number } }) => {
      if (loc.params) mocks.route.params.rom = String(loc.params.rom);
    },
  );
  return {
    onBeforeRouteLeave: vi.fn((guard: (to: unknown) => unknown) => {
      mocks.leaveGuard = guard;
    }),
    useRoute: () => {
      mocks.route.query = mocks.query;
      return mocks.route;
    },
    useRouter: () => mocks.router,
  };
});

vi.mock("@/app/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform", STREAM: "stream" },
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/app/islands/snapshots/api", () => ({
  default: { getSnapshot: mocks.getSnapshot },
}));

vi.mock("@/app/islands/streaming/api", () => ({
  default: {
    fetchStatePicks: mocks.fetchStatePicks,
    loadState: mocks.loadState,
    saveState: mocks.saveState,
    swapGame: mocks.swapGame,
    setVolume: mocks.setVolume,
  },
  isMemoryCardImportDetail: () => false,
}));

vi.mock("@/app/stores/auth", () => ({
  default: () => ({ user: { id: 1 }, scopes: [] }),
}));

vi.mock("@/app/stores/playing", () => ({
  default: () => ({ setPlaying: vi.fn(), setStageActive: vi.fn() }),
}));

vi.mock("@/app/stores/roms", () => ({
  default: () => ({ getDetailedRom: () => null }),
}));

vi.mock("@/app/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => null }),
}));

vi.mock("@/app/islands/streaming/store", async (importOriginal) => {
  const { ref } = await import("vue");
  mocks.streamingOff = ref(false);
  const actual =
    await importOriginal<typeof import("@/app/islands/streaming/store")>();
  return {
    ...actual,
    useStreamingStore: () => ({
      claimSession: mocks.claimSession,
      // A test can hand each platform its own station; otherwise every
      // platform shares the one container.
      containerForPlatform: (slug: string) =>
        mocks.streamingOff.value
          ? null
          : mocks.containers && slug in mocks.containers
            ? mocks.containers[slug]
            : mocks.container,
      containerCapabilities: (container: Record<string, unknown> | null) =>
        container
          ? ((container.caps as Record<string, unknown> | undefined) ??
            mocks.capabilities)
          : {},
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

vi.mock("@/app/composables/useActivityPresence", () => ({
  useActivityPresence: (
    rom: () => number | undefined,
    tick: () => Promise<void>,
  ) => {
    mocks.presenceRom = rom;
    mocks.presenceTick = tick;
    return {
      start: vi.fn(),
      stopHeartbeat: vi.fn(),
      emitStop: vi.fn(),
      stop: vi.fn(),
    };
  },
}));

vi.mock("@/app/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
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

vi.mock("@/app/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

vi.mock("@/app/composables/useMultiplayerPref", async () => {
  const { ref } = await import("vue");
  return { useMultiplayerPref: () => ({ multiplayerOnPlay: ref(false) }) };
});

vi.mock("@/lib/composables/useInputModality", async () => {
  const { ref } = await import("vue");
  return { useInputModality: () => ({ modality: ref("mouse") }) };
});

vi.mock("@/app/composables/usePageTitle", () => ({ usePageTitle: vi.fn() }));

vi.mock("@/app/composables/usePlaySession", () => ({
  usePlaySession: () => mocks.playSession,
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => mocks.snackbar,
}));

vi.mock("@/app/composables/useSocketEvent", () => ({
  useSocketEvent: (event: string, handler: (payload: unknown) => unknown) => {
    mocks.socketHandlers[event] = handler;
  },
}));

vi.mock("@/app/composables/useStageActive", () => ({
  useStageActive: vi.fn(),
  usePlayingWhile: vi.fn(),
}));

vi.mock("@/lib/composables/useUnloadGuard", () => ({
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
    leaveFullscreen: () => mocks.leaveFullscreen(),
    focusStream: () => {},
    // Declines, as a cross-origin container does, so volume goes to the broker.
    postToStream: () => false,
  },
  (slots) => [
    slots.bar?.({ isFullscreen: false, toggleFullscreen: () => {} }),
    slots.overlay?.(),
  ],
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
  channels: ChannelSchema[] = [],
): DetailedRom {
  return detailedRomFixture({
    id: 3,
    name: "Archer Maclean's 3D Pool (USA)",
    platform_slug: "gba",
    platform_display_name: "Game Boy Advance",
    fs_name: "Archer Maclean's 3D Pool (USA).gba",
    files,
    user_saves: saves,
    user_channels: channels,
    all_user_states: states.map((state) => ({ ...state, username: "admin" })),
    user_screenshots: [],
  });
}

async function launch(opts: {
  picker: boolean;
  resumesFromArchive?: boolean;
  saves?: SaveSchema[];
  channels?: ChannelSchema[];
  states?: StateSchema[];
  liveStates?: boolean;
  memoryCards?: boolean;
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
    resumes_from_archive: opts.resumesFromArchive ?? false,
    supports_live_states: opts.liveStates ?? true,
    import_kinds: opts.imports ?? [],
    supports_memory_cards: opts.memoryCards ?? false,
    supports_multiplayer: false,
  };
  mocks.getRom.mockResolvedValue({
    data: romWith(
      opts.saves ?? ARCHIVES,
      opts.states,
      opts.files,
      opts.channels,
    ),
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

  it("shows the archive paired with the state it resumes, not the newest", async () => {
    const wrapper = await launch({
      picker: true,
      states: [stateFixture({ id: 7, emulator: "retroarch", save_id: 2 })],
    });

    expect(vmOf(wrapper).selectedState?.id).toBe(7);
    expect(vmOf(wrapper).selectedSave?.id).toBe(2);

    // Still the backend's default, so the claim names no save.
    await wrapper.find(".r-stream__play").trigger("click");
    await flushPromises();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
  });

  it("shows the newest archive once the state is cleared", async () => {
    const wrapper = await launch({
      picker: true,
      states: [stateFixture({ id: 7, emulator: "retroarch", save_id: 2 })],
    });

    vmOf(wrapper).selectedState = null;
    await flushPromises();

    expect(vmOf(wrapper).selectedSave?.id).toBe(3);
  });

  it.each([
    { picker: false, resumesFromArchive: false },
    { picker: true, resumesFromArchive: true },
  ])(
    "keeps the newest where a paired archive would not be restored (%o)",
    async (opts) => {
      const wrapper = await launch({
        ...opts,
        states: [stateFixture({ id: 7, emulator: "retroarch", save_id: 2 })],
      });

      expect(vmOf(wrapper).selectedSave?.id).toBe(3);
    },
  );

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

describe("Stream save channels picker", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
  });

  function lane(
    id: string,
    label: string,
    snapshotId: number,
    createdAt: string,
    over: Partial<ChannelSchema> = {},
    saveOver: { id?: number; file_name?: string; emulator?: string } = {},
  ): ChannelSchema {
    const snap = snapshotFixture({
      id: snapshotId,
      channel_id: id,
      created_at: createdAt,
      save: {
        ...snapshotFixture().save!,
        id: saveOver.id ?? snapshotId * 10,
        file_name:
          saveOver.file_name ?? `Pool [retroarch ${snapshotId}].saves.zip`,
        emulator: saveOver.emulator ?? "retroarch",
      },
    });
    return channelFixture({
      id,
      label,
      is_own: true,
      is_hardcore: false,
      current_snapshot_id: snapshotId,
      current: snap,
      snapshot_count: 2,
      ...over,
    });
  }

  it("lists own non-hardcore lanes newest current first and defaults to the newest", async () => {
    const olderLane = lane(
      "lane-old",
      "default",
      10,
      "2026-09-14T01:00:00Z",
      {},
      { id: 100 },
    );
    const newerLane = lane(
      "lane-new",
      "speedrun",
      20,
      "2026-09-14T05:00:00Z",
      {},
      { id: 200 },
    );
    const hardcoreLane = lane(
      "lane-hc",
      "hardcore",
      30,
      "2026-09-14T09:00:00Z",
      { is_hardcore: true },
    );
    const otherUserLane = lane(
      "lane-other",
      "public",
      40,
      "2026-09-14T10:00:00Z",
      { is_own: false, is_public: true },
    );
    const heldSave = save(200, "Pool [retroarch 20].saves.zip", {
      channel_id: "lane-new",
    });
    const legacySave = save(1, "Pool [retroarch legacy].saves.zip", {
      channel_id: null,
    });

    const wrapper = await launch({
      picker: true,
      saves: [heldSave, legacySave],
      channels: [olderLane, newerLane, hardcoreLane, otherUserLane],
      picks: { native: [], pickable: [], default_channel_id: "lane-new" },
    });

    const picker = wrapper.findComponent(StreamSavePicker);
    expect(picker.exists()).toBe(true);
    expect((picker.props("lanes") as ChannelSchema[]).map((c) => c.id)).toEqual(
      ["lane-new", "lane-old"],
    );
    expect(
      (picker.props("legacySaves") as SaveSchema[]).map((s) => s.id),
    ).toEqual([1]);
    expect(picker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-new",
      snapshotId: null,
    });

    // Untouched default leaves saveId, channelId, and snapshotId off the claim.
    await (wrapper.vm as unknown as StreamVm).onPlay();
    const call = mocks.claimSession.mock.calls[0]!;
    expect(call[2]).toBeUndefined();
    expect(call[7]).toBeUndefined();
    expect(call[8]).toBeUndefined();
  });

  it("sends channel_id and optional snapshot_id on claim without save_id", async () => {
    const laneA = lane("lane-a", "default", 10, "2026-09-14T01:00:00Z");
    const laneB = lane("lane-b", "alt", 20, "2026-09-14T02:00:00Z");

    const wrapper = await launch({
      picker: true,
      saves: [],
      channels: [laneA, laneB],
    });
    const picker = wrapper.findComponent(StreamSavePicker);

    await picker.vm.$emit("select", {
      kind: "lane",
      channelId: "lane-a",
      snapshotId: null,
    });
    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![7]).toBe("lane-a");
    expect(mocks.claimSession.mock.calls[0]![8]).toBeUndefined();

    mocks.claimSession.mockClear();
    const olderSnap = snapshotFixture({
      id: 8,
      channel_id: "lane-a",
      save: {
        ...snapshotFixture().save!,
        id: 80,
        file_name: "Pool [retroarch 8].saves.zip",
        emulator: "retroarch",
      },
    });
    await picker.vm.$emit("historyLoaded", "lane-a", [
      laneA.current!,
      olderSnap,
    ]);
    await picker.vm.$emit("select", {
      kind: "lane",
      channelId: "lane-a",
      snapshotId: 8,
    });
    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![7]).toBe("lane-a");
    expect(mocks.claimSession.mock.calls[0]![8]).toBe(8);
  });

  it("sends save_id and omits channel_id when a legacy save is picked", async () => {
    const laneA = lane("lane-a", "default", 10, "2026-09-14T01:00:00Z");
    const legacy = save(5, "Pool [retroarch legacy].saves.zip", {
      channel_id: null,
    });

    const wrapper = await launch({
      picker: true,
      saves: [legacy],
      channels: [laneA],
    });
    const picker = wrapper.findComponent(StreamSavePicker);

    await picker.vm.$emit("select", { kind: "save", saveId: 5 });
    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBe(5);
    expect(mocks.claimSession.mock.calls[0]![7]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![8]).toBeUndefined();
  });

  it("does not show lanes for whole-memory-card containers", async () => {
    const laneA = lane("lane-a", "default", 10, "2026-09-14T01:00:00Z");
    const wrapper = await launch({
      picker: true,
      memoryCards: true,
      saves: ARCHIVES,
      channels: [laneA],
    });

    expect(wrapper.findComponent(StreamSavePicker).exists()).toBe(false);
    expect(saveList(wrapper)).toBeDefined();
  });

  it("does not highlight a missing or non-default legacy save when no default lane exists", async () => {
    const foreignLane = lane(
      "lane-foreign",
      "ps2",
      10,
      "2026-09-14T01:00:00Z",
      {},
      { file_name: "Pool [pcsx2].saves.zip", emulator: "pcsx2" },
    );
    const missingLegacy = save(5, "Pool [retroarch].saves.zip", {
      channel_id: null,
      missing_from_fs: true,
    });
    const foreignLegacy = save(6, "Pool [pcsx2].saves.zip", {
      channel_id: null,
      emulator: "pcsx2",
    });

    const wrapper = await launch({
      picker: true,
      imports: ["save"],
      saves: [missingLegacy, foreignLegacy],
      channels: [foreignLane],
    });

    const picker = wrapper.findComponent(StreamSavePicker);
    expect(picker.props("selected")).toBeNull();

    await (wrapper.vm as unknown as StreamVm).onPlay();
    const call = mocks.claimSession.mock.calls[0]!;
    expect(call[2]).toBeUndefined();
    expect(call[7]).toBeUndefined();
    expect(call[8]).toBeUndefined();
  });

  it("drops an explicit lane pick if config drops save imports or a picked snapshot vanishes", async () => {
    const nativeLane = lane(
      "lane-native",
      "default",
      10,
      "2026-09-14T01:00:00Z",
    );
    const foreignLane = lane(
      "lane-foreign",
      "ps2",
      20,
      "2026-09-14T02:00:00Z",
      {},
      { file_name: "Pool [pcsx2].saves.zip", emulator: "pcsx2" },
    );

    const wrapper = await launch({
      picker: true,
      imports: ["save"],
      saves: [],
      channels: [nativeLane, foreignLane],
      picks: { native: [], pickable: [], default_channel_id: "lane-native" },
    });
    const picker = wrapper.findComponent(StreamSavePicker);

    await picker.vm.$emit("select", {
      kind: "lane",
      channelId: "lane-foreign",
      snapshotId: null,
    });
    expect(picker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-foreign",
      snapshotId: null,
    });

    // Broker stops advertising save imports; foreignLane is no longer restorable.
    mocks.container = { ...mocks.container, import_kinds: [] };
    mocks.streamingOff.value = true;
    await nextTick();
    mocks.streamingOff.value = false;
    await nextTick();

    const refreshedPicker = wrapper.findComponent(StreamSavePicker);
    expect(refreshedPicker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-native",
      snapshotId: null,
    });

    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![7]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![8]).toBeUndefined();

    // Picking a snapshot that is not present in loaded history or current is also rejected.
    mocks.claimSession.mockClear();
    await refreshedPicker.vm.$emit("select", {
      kind: "lane",
      channelId: "lane-native",
      snapshotId: 999,
    });
    expect(refreshedPicker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-native",
      snapshotId: null,
    });
    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![7]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![8]).toBeUndefined();
  });

  it("honors channel and snapshot query params on mount and shows a rewind notice for older snapshots", async () => {
    const laneA = lane("lane-a", "default", 20, "2026-09-14T02:00:00Z");
    const olderSnap = snapshotFixture({
      id: 19,
      channel_id: "lane-a",
      save: {
        ...snapshotFixture().save!,
        id: 190,
        file_name: "Pool [retroarch 19].saves.zip",
        emulator: "retroarch",
      },
    });
    mocks.getSnapshot.mockResolvedValueOnce({ data: olderSnap });
    mocks.query = { channel: "lane-a", snapshot: "19" };

    const wrapper = await launch({
      picker: true,
      saves: [],
      channels: [laneA],
    });
    await flushPromises();

    expect(mocks.getSnapshot).toHaveBeenCalledWith({ id: 19 });
    const picker = wrapper.findComponent(StreamSavePicker);
    expect(picker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-a",
      snapshotId: 19,
    });
    expect(wrapper.findComponent({ name: "RAlert" }).props("text")).toBe(
      "play.snapshot-rewinds",
    );

    await (wrapper.vm as unknown as StreamVm).onPlay();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![7]).toBe("lane-a");
    expect(mocks.claimSession.mock.calls[0]![8]).toBe(19);
  });

  it("warns when a snapshot requested via query param is not restorable", async () => {
    const laneA = lane("lane-a", "default", 20, "2026-09-14T02:00:00Z");
    const foreignSnap = snapshotFixture({
      id: 18,
      channel_id: "lane-a",
      save: {
        ...snapshotFixture().save!,
        id: 180,
        file_name: "Pool [pcsx2].saves.zip",
        emulator: "pcsx2",
      },
    });
    mocks.getSnapshot.mockResolvedValueOnce({ data: foreignSnap });
    mocks.query = { channel: "lane-a", snapshot: "18" };

    const wrapper = await launch({
      picker: true,
      saves: [],
      channels: [laneA],
      picks: { native: [], pickable: [], default_channel_id: "lane-a" },
    });
    await flushPromises();

    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.snapshot-unavailable",
    );
    expect(wrapper.findComponent(StreamSavePicker).props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-a",
      snapshotId: null,
    });
  });

  it("clears an auto-preselected native state when streaming from a queried snapshot", async () => {
    const laneA = lane("lane-a", "default", 20, "2026-09-14T02:00:00Z");
    const olderSnap = snapshotFixture({
      id: 19,
      channel_id: "lane-a",
      save: {
        ...snapshotFixture().save!,
        id: 190,
        file_name: "Pool [retroarch 19].saves.zip",
        emulator: "retroarch",
      },
    });
    const nativeState = stateFixture({
      id: 700,
      file_name: "Pool [retroarch].state",
      emulator: "retroarch",
    });
    mocks.getSnapshot.mockResolvedValueOnce({ data: olderSnap });
    mocks.query = { channel: "lane-a", snapshot: "19" };

    let resolvePicks!: (picks: StreamStatePicksSchema) => void;
    const deferredPicks = new Promise<StreamStatePicksSchema>((resolve) => {
      resolvePicks = resolve;
    });

    const wrapper = await launch({
      picker: true,
      saves: [],
      channels: [laneA],
      states: [nativeState],
      picks: deferredPicks,
    });
    await flushPromises();

    // Even when state picks resolve after applyLaunchQuery, native[0] must not
    // auto-preselect over the requested snapshot.
    resolvePicks({ native: [700], pickable: [700] });
    await flushPromises();

    expect(vmOf(wrapper).selectedState).toBeNull();
    await vmOf(wrapper).onPlay();
    expect(mocks.claimSession.mock.calls[0]![1]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![2]).toBeUndefined();
    expect(mocks.claimSession.mock.calls[0]![7]).toBe("lane-a");
    expect(mocks.claimSession.mock.calls[0]![8]).toBe(19);
  });

  it("keeps a queried snapshot older than page 1 selected after history loads", async () => {
    const laneA = lane("lane-a", "default", 30, "2026-09-14T02:00:00Z");
    const oldQueriedSnap = snapshotFixture({
      id: 5,
      channel_id: "lane-a",
      save: {
        ...snapshotFixture().save!,
        id: 50,
        file_name: "Pool [retroarch 5].saves.zip",
        emulator: "retroarch",
      },
    });
    const page1 = Array.from({ length: 20 }, (_, i) =>
      snapshotFixture({
        id: 30 - i,
        channel_id: "lane-a",
        save: {
          ...snapshotFixture().save!,
          id: 300 - i,
          file_name: `Pool [retroarch ${30 - i}].saves.zip`,
          emulator: "retroarch",
        },
      }),
    );
    mocks.getSnapshot.mockResolvedValueOnce({ data: oldQueriedSnap });
    mocks.query = { channel: "lane-a", snapshot: "5" };

    const wrapper = await launch({
      picker: true,
      saves: [],
      channels: [laneA],
    });
    await flushPromises();

    const picker = wrapper.findComponent(StreamSavePicker);
    picker.vm.$emit("historyLoaded", "lane-a", page1);
    await flushPromises();

    expect(picker.props("selected")).toEqual({
      kind: "lane",
      channelId: "lane-a",
      snapshotId: 5,
    });
    expect(wrapper.findComponent({ name: "RAlert" }).props("text")).toBe(
      "play.snapshot-rewinds",
    );

    await vmOf(wrapper).onPlay();
    expect(mocks.claimSession.mock.calls[0]![7]).toBe("lane-a");
    expect(mocks.claimSession.mock.calls[0]![8]).toBe(5);
  });
});

type UserState = DetailedRom["all_user_states"][number];

type StreamVm = {
  onPlay: () => Promise<void>;
  performStop: () => Promise<void>;
  handleSwapGame: (romId: number, platform?: string) => Promise<void>;
  handleStop: () => Promise<void>;
  handleSaveAndExit: () => Promise<void>;
  exitSaveAndQuit: () => Promise<void>;
  exitWithoutSaving: () => Promise<void>;
  openGameSwap: () => Promise<void>;
  openExitDialog: () => Promise<void>;
  exitKeepPlaying: () => void;
  backToRom: () => void;
  container: { name: string; platform?: string } | null;
  selectedSave: SaveSchema | null;
  handleSessionStatus: (
    status: SessionStatusSchema | null,
    fromNotice?: boolean,
  ) => Promise<void>;
  showGameSwap: boolean;
  gameSwapMounted: boolean;
  noGameRunning: boolean;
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
  title: string;
  stateActionBusy: boolean;
  canSwapDisc: boolean;
  showManualDiscHint: boolean;
};

type VNodeLike = { props: unknown; children: unknown };

function flattenVNodes(nodes: unknown): VNodeLike[] {
  const out: VNodeLike[] = [];
  const walk = (n: unknown): void => {
    if (Array.isArray(n)) n.forEach(walk);
    else if (n && typeof n === "object" && "props" in n) {
      out.push(n as VNodeLike);
      walk((n as VNodeLike).children);
    }
  };
  walk(nodes);
  return out;
}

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
      ROM_PATCHER: { SUPPORTED_EXTENSIONS: [".ips"], ARCHIVE_EXTENSIONS: [] },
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

function axiosError(status: number, data: unknown): Error {
  return Object.assign(new Error("x"), {
    isAxiosError: true,
    response: { status, data },
  });
}

function timeoutError(): Error {
  return Object.assign(new Error("timeout"), {
    isAxiosError: true,
    code: "ECONNABORTED",
  });
}

describe("Stream in-session game swap", () => {
  beforeEach(() => {
    mocks.claimSession.mockResolvedValue(CLAIM);
    mocks.containers = null;
    mocks.route.params.rom = "3";
  });

  afterEach(() => {
    mocks.containers = null;
    mocks.capabilities = {};
    mocks.route.params.rom = "3";
  });

  async function playing() {
    const wrapper = await launch({ picker: false });
    await vmOf(wrapper).onPlay();
    await launchReady();
    await flushPromises();
    return wrapper;
  }

  function swapPhase(payload: Record<string, unknown>): void {
    const handler = mocks.socketHandlers["streaming:swap-phase"]!;
    expect(handler).toBeTypeOf("function");
    handler({ platform: "gba", ...CLAIM, ...payload });
  }

  it("shows the phase of this claim's swap", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-saving",
    );
    swapPhase({ phase: "launching" });
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-launching",
    );
  });

  it("ignores another claim's swap", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving", claimed_at: "2026-01-01T00:00:00" });
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
  });

  it("says the current game keeps running when the swap was refused", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(409, { detail: "That game is no longer in the collection" }),
    );
    await vmOf(wrapper).handleSwapGame(99);
    expect(mocks.snackbar.error).toHaveBeenCalledWith("play.swap-failed-save", {
      timeout: 6000,
    });
  });

  it("says the room is between games once the launch step failed", async () => {
    await playing();
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "launching", rom_id: 99 });
    swapPhase({ phase: "failed", rom_id: 99 });
    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
  });

  it("stays neutral when the save step failed without a status", async () => {
    // When a memory card cannot be filed, the old game stops and the push says
    // failed with no rom, so a bare failed push cannot claim the game still runs.
    await playing();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "failed" });
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenCalledWith("play.swap-game-failed", {
      timeout: 6000,
    });
  });

  it("names the launch when a failed push carries the next game", async () => {
    // The backend names the game on a failed push only when the launch failed.
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "failed", rom_id: 99 });
    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
    // A retry starts from between games, at the launch.
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-launching",
    );
  });

  it("stays neutral on a 400 that lands after the swap-out", async () => {
    // A refused save of the next game answers 400 once the old one is out.
    const wrapper = await playing();
    let reject!: (err: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((_, r) => {
        reject = r;
      }),
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const swap = vmOf(wrapper).handleSwapGame(99);
      swapPhase({ phase: "saving" });
      reject(axiosError(400, { detail: "The save was refused" }));
      await swap;
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenCalledWith("play.swap-game-failed", {
      timeout: 6000,
    });
  });

  it("shows the more specific text when it follows a neutral one", async () => {
    // A neutral push comes first, then a sharper one, and the sharper text shows.
    await playing();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "failed" });
      vi.advanceTimersByTime(3100);
      swapPhase({ phase: "failed", rom_id: 99 });
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error.mock.calls.map((c) => c[0])).toEqual([
      "play.swap-game-failed",
      "play.swap-failed-launch",
    ]);
  });

  it("drops a neutral text once a more specific one has shown", async () => {
    const wrapper = await playing();
    let reject!: (err: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((_, r) => {
        reject = r;
      }),
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const swap = vmOf(wrapper).handleSwapGame(99);
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "launching", rom_id: 99 });
      swapPhase({ phase: "failed", rom_id: 99 });
      // The card that could not be filed answers 502 with the app's detail.
      reject(axiosError(502, { detail: "The memory card could not be saved" }));
      await swap;
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error.mock.calls.map((c) => c[0])).toEqual([
      "play.swap-failed-launch",
    ]);
  });

  it("keeps the exits locked while another tab's swap holds the lock", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(409, { detail: "A game swap is already running" }),
    );
    await vmOf(wrapper).handleSwapGame(99);
    await flushPromises();
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
    // That swap's own pushes end it here.
    mocks.getRom.mockResolvedValue({ data: { ...romWith([]), id: 42 } });
    swapPhase({ phase: "launching", rom_id: 42 });
    swapPhase({ phase: "ready", rom_id: 42 });
    await flushPromises();
    expect(vmOf(wrapper).rom.id).toBe(42);
  });

  it("does not say the game keeps running when the session is gone", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(404, { detail: "No active session for platform 'gba'" }),
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      await vmOf(wrapper).handleSwapGame(99);
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    const keys = mocks.snackbar.error.mock.calls.map((c) => c[0]);
    expect(keys).not.toContain("play.swap-failed-save");
    expect(mocks.fetchSessionStatus).toHaveBeenCalled();
  });

  it("names a failed retry from between games as between games", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "launching", rom_id: 99 });
    swapPhase({ phase: "failed", rom_id: 99 });
    mocks.snackbar.error.mockClear();
    // The backend skips the save on a retry and pushes failed with no rom.
    let reject!: (err: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((_, r) => {
        reject = r;
      }),
    );
    const retry = vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-launching",
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      swapPhase({ phase: "failed" });
      reject(axiosError(502, { detail: "Broker failed" }));
      await retry;
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
  });

  it("shows one snackbar when the HTTP error lands before the failed push", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(502, { detail: "Broker failed" }),
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      await vmOf(wrapper).handleSwapGame(99);
      // The push names the next game, so the launch failed.
      swapPhase({ phase: "failed", rom_id: 99 });
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
  });

  it("shows one snackbar when the failed push lands before the HTTP error", async () => {
    const wrapper = await playing();
    let reject!: (err: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((_, r) => {
        reject = r;
      }),
    );
    const swap = vmOf(wrapper).handleSwapGame(99);
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "launching", rom_id: 99 });
    swapPhase({ phase: "failed", rom_id: 99 });
    reject(axiosError(502, { detail: "The broker failed the swap" }));
    await swap;
    await flushPromises();
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
  });

  it("treats a gateway timeout without a detail as no answer", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(axiosError(504, "<html>"));
    await vmOf(wrapper).handleSwapGame(99);
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
  });

  it("clears a swap whose answer and pushes were all lost", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      mocks.fetchSessionStatus.mockResolvedValue({
        status: "active",
        platform: "gba",
      });
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99);
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("ignores an ended status from a poll while a swap runs", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "launching", rom_id: 99 });
    await vmOf(wrapper).handleSessionStatus({
      status: "ended",
      platform: "gba",
    });
    expect(vmOf(wrapper).playerState).toBe("playing");
  });

  it("disables stop and save-and-exit while a swap runs", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    await flushPromises();
    mocks.saveAndExit.mockClear();
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).handleStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
    expect(mocks.saveAndExit).not.toHaveBeenCalled();
  });

  it("follows the room to the new game's title", async () => {
    await playing();
    mocks.getRom.mockClear();
    mocks.getRom.mockResolvedValue({ data: romWith([], undefined, undefined) });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(mocks.getRom).toHaveBeenCalledWith({ romId: 99 });
  });
  it("keeps the phase and shows no snackbar when the request times out", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(timeoutError());
    await vmOf(wrapper).handleSwapGame(99);
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
  });

  it("clears the overlay after the request answers even without a push", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      mocks.getRom.mockResolvedValue({
        data: romWith([], undefined, undefined),
      });
      mocks.swapGame.mockResolvedValue({
        data: {
          status: "ok",
          platform: "gba",
          container: "c",
          rom_id: 99,
          rom_name: "x",
        },
      });
      await vmOf(wrapper).handleSwapGame(99);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
      vi.advanceTimersByTime(1600);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("moves the held station and slot to the new platform's emulator", async () => {
    const wrapper = await playing();
    const old = vmOf(wrapper);
    mocks.container = { ...mocks.container, platform: "snes", label: "SNES" };
    mocks.getRom.mockResolvedValue({ data: romWith([], undefined, undefined) });
    swapPhase({ phase: "ready", rom_id: 99, platform: "snes" });
    await flushPromises();
    expect(old.container?.platform).toBe("snes");
  });

  it("keeps saving under the new platform when the new rom cannot be loaded", async () => {
    mocks.saveAndExit.mockResolvedValue({ released: true, saved: true });
    const wrapper = await playing();
    mocks.getRom.mockRejectedValue(new Error("nope"));
    swapPhase({ phase: "ready", rom_id: 99, platform: "snes" });
    await flushPromises();
    wrapper.unmount();
    expect(mocks.saveAndExit.mock.calls[0]![0]).toBe("snes");
  });

  function barButton(wrapper: VueWrapper, tooltip: string) {
    return wrapper
      .findAllComponents(RButton)
      .find((b) => propOf(b, "tooltip") === tooltip);
  }

  it("keeps every exit path shut while a swap runs", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    await flushPromises();
    mocks.saveAndExit.mockClear();
    mocks.releaseSession.mockClear();
    const vm = vmOf(wrapper);
    await vm.handleSaveAndExit();
    await vm.exitSaveAndQuit();
    await vm.exitWithoutSaving();
    await vm.performStop();
    await vm.performSaveAndExit();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
    expect(mocks.saveAndExit).not.toHaveBeenCalled();
    expect(vm.playerState).toBe("playing");
    expect(propOf(barButton(wrapper, "play.stream-stop")!, "disabled")).toBe(
      true,
    );
    expect(
      propOf(barButton(wrapper, "play.stream-save-and-exit")!, "disabled"),
    ).toBe(true);
  });

  it("still ends the session on an admin kill during a swap", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "launching", rom_id: 99 });
    endSession({ platform: "gba", container: "WEBSTATION-DEV" });
    await flushPromises();
    expect(vmOf(wrapper).playerState).toBe("exited");
    expect(vmOf(wrapper).endedDialogOpen).toBe(true);
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
  });

  it("keeps the exits locked when a network error leaves the swap unknown", async () => {
    // The request may have reached the server, which then holds the lock.
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      Object.assign(new Error("Network Error"), {
        isAxiosError: true,
        code: "ERR_NETWORK",
      }),
    );
    await vmOf(wrapper).handleSwapGame(99);
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("offers the old game again and disables state actions after a failed launch", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "launching", rom_id: 99 });
    swapPhase({ phase: "failed", rom_id: 99 });
    await flushPromises();
    await vmOf(wrapper).openGameSwap();
    await flushPromises();
    expect(propOf(wrapper.findComponent(GameSwapDialog), "currentRom")).toBe(
      null,
    );
    expect(vmOf(wrapper).noGameRunning).toBe(true);
    for (const tip of ["play.stream-save-state", "play.stream-load-state"]) {
      expect(propOf(barButton(wrapper, tip)!, "disabled")).toBe(true);
    }
  });

  it("follows a game again after a swap back and forth while its details load", async () => {
    const wrapper = await playing();
    mocks.getRom.mockReturnValue(new Promise(() => {}));
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    mocks.getRom.mockResolvedValue({ data: { ...romWith([]), id: 42 } });
    swapPhase({ phase: "ready", rom_id: vmOf(wrapper).rom.id });
    await flushPromises();
    mocks.getRom.mockClear();
    mocks.getRom.mockResolvedValue({ data: { ...romWith([]), id: 99 } });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(mocks.getRom).toHaveBeenCalledWith({ romId: 99 });
  });

  it("settles a swap the room reports active once the backend ceiling passed", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99);
      mocks.fetchSessionStatus.mockResolvedValue({
        status: "active",
        platform: "gba",
      });
      // An active status early on proves nothing: the claim is held between
      // the two games.
      await vmOf(wrapper).handleSessionStatus({
        status: "active",
        platform: "gba",
      });
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
      vi.setSystemTime(Date.now() + 770 * 1000);
      await vmOf(wrapper).handleSessionStatus({
        status: "active",
        platform: "gba",
      });
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("adopts the new platform when the safety clear finds the room there", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      mocks.getRom.mockResolvedValue({ data: romWith([]) });
      mocks.swapGame.mockRejectedValue(timeoutError());
      mocks.fetchSessionStatus.mockImplementation((platform: string) =>
        Promise.resolve(
          platform === "snes"
            ? { status: "active", platform: "snes" }
            : { status: "ended", platform },
        ),
      );
      await vmOf(wrapper).handleSwapGame(99, "snes");
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
      mocks.releaseSession.mockResolvedValue(true);
      await vmOf(wrapper).performStop();
      expect(mocks.releaseSession.mock.calls.at(-1)![0]).toBe("snes");
    } finally {
      vi.useRealTimers();
    }
  });

  it("drops an answer that lands after the view is gone", async () => {
    const wrapper = await playing();
    let answer!: (value: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const swap = vmOf(wrapper).handleSwapGame(99);
    wrapper.unmount();
    mocks.getRom.mockClear();
    answer({
      data: {
        status: "ok",
        platform: "gba",
        container: "c",
        rom_id: 99,
        rom_name: "x",
      },
    });
    await swap;
    await flushPromises();
    expect(mocks.getRom).not.toHaveBeenCalled();
    expect(mocks.router.replace).not.toHaveBeenCalled();
  });

  it("closes the picker when a push says the swap is done", async () => {
    const wrapper = await playing();
    await vmOf(wrapper).openGameSwap();
    expect(vmOf(wrapper).showGameSwap).toBe(true);
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(vmOf(wrapper).showGameSwap).toBe(false);
  });

  it("moves the page to the game now running without a new claim", async () => {
    await playing();
    mocks.claimSession.mockClear();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(mocks.router.replace).toHaveBeenCalledWith({
      fullPath: "/rom/99/stream",
      params: { rom: 99 },
    });
    expect(mocks.claimSession).not.toHaveBeenCalled();
  });

  it("leaves fullscreen before it opens the picker", async () => {
    const wrapper = await playing();
    mocks.leaveFullscreen.mockClear();
    await vmOf(wrapper).openGameSwap();
    expect(mocks.leaveFullscreen).toHaveBeenCalledTimes(1);
  });

  it("mounts the picker only once it is first opened", async () => {
    const wrapper = await playing();
    expect(wrapper.findComponent(GameSwapDialog).exists()).toBe(false);
    await vmOf(wrapper).openGameSwap();
    await flushPromises();
    expect(wrapper.findComponent(GameSwapDialog).exists()).toBe(true);
  });

  it("keeps the newest game when an older swap's details land late", async () => {
    const wrapper = await playing();
    const pending: Record<number, (v: unknown) => void> = {};
    mocks.getRom.mockImplementation(
      ({ romId }: { romId: number }) =>
        new Promise((resolve) => {
          pending[romId] = resolve;
        }),
    );
    swapPhase({ phase: "ready", rom_id: 98 });
    swapPhase({ phase: "ready", rom_id: 99 });
    pending[99]!({ data: { ...romWith([]), id: 99 } });
    await flushPromises();
    pending[98]!({ data: { ...romWith([]), id: 98 } });
    await flushPromises();
    expect(vmOf(wrapper).rom.id).toBe(99);
  });

  it("saves state into the new station's slot after a cross-platform swap", async () => {
    const wrapper = await playing();
    mocks.containers = {
      snes: {
        ...mocks.container,
        name: "SNES-STATION",
        caps: { maxSlots: 4, autosaveSlot: 7 },
      },
    };
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99, platform: "snes" });
    await flushPromises();
    mocks.saveState.mockResolvedValue({});
    await vmOf(wrapper).handleSaveState();
    expect(mocks.saveState.mock.calls[0]!.slice(0, 2)).toEqual(["snes", 7]);
  });

  it("saves and exits into the new station's slot after a cross-platform swap", async () => {
    const wrapper = await playing();
    mocks.containers = {
      snes: {
        ...mocks.container,
        name: "SNES-STATION",
        caps: { maxSlots: 4, autosaveSlot: 7 },
      },
    };
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99, platform: "snes" });
    await flushPromises();
    mocks.saveAndExit.mockResolvedValue({ released: true, saved: true });
    await vmOf(wrapper).performSaveAndExit();
    expect(mocks.saveAndExit.mock.calls[0]!.slice(0, 2)).toEqual(["snes", 7]);
  });

  it("keeps the lock after a lost connection once a push showed the swap running", async () => {
    const wrapper = await playing();
    let reject!: (err: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((_, r) => {
        reject = r;
      }),
    );
    const swap = vmOf(wrapper).handleSwapGame(99);
    swapPhase({ phase: "saving" });
    reject(
      Object.assign(new Error("Network Error"), {
        isAxiosError: true,
        code: "ERR_NETWORK",
      }),
    );
    await swap;
    await flushPromises();
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("tells the host when a lost swap could not be settled", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99);
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
      expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
      expect(mocks.snackbar.error).toHaveBeenCalledWith(
        "play.swap-game-failed",
        { timeout: 6000 },
      );
      // Nothing says whether a game runs, so a refused retry stays neutral
      // rather than claiming the current game keeps running.
      mocks.snackbar.error.mockClear();
      mocks.swapGame.mockRejectedValue(
        axiosError(409, { detail: "That game is no longer in the collection" }),
      );
      await vmOf(wrapper).handleSwapGame(98);
      vi.advanceTimersByTime(3100);
      expect(mocks.snackbar.error).toHaveBeenCalledWith(
        "play.swap-game-failed",
        { timeout: 6000 },
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a newer swap intact when an older request fails late", async () => {
    const wrapper = await playing();
    let rejectFirst!: (err: unknown) => void;
    mocks.swapGame.mockReturnValueOnce(
      new Promise((_, r) => {
        rejectFirst = r;
      }),
    );
    const first = vmOf(wrapper).handleSwapGame(99);
    swapPhase({ phase: "saving" });
    // The backend ended the first swap; the host starts another at once.
    swapPhase({ phase: "failed" });
    mocks.swapGame.mockReturnValueOnce(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    mocks.snackbar.error.mockClear();
    rejectFirst(axiosError(502, { detail: "Broker failed" }));
    await first;
    await flushPromises();
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-saving",
    );
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("keeps an open exit dialog across a swap and moves the page once it closes", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    await vmOf(wrapper).openExitDialog();
    mocks.router.replace.mockClear();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(vmOf(wrapper).exitDialogOpen).toBe(true);
    expect(mocks.router.replace).not.toHaveBeenCalled();
    vmOf(wrapper).exitKeepPlaying();
    await flushPromises();
    expect(mocks.router.replace).toHaveBeenCalledTimes(1);
  });

  it("saves the outgoing game into the station's autosave slot", async () => {
    mocks.capabilities = { autosaveSlot: 5 };
    const wrapper = await playing();
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(99);
    await flushPromises();
    expect(mocks.swapGame.mock.calls[0]![4]).toBe(5);
  });

  it("keeps the held station on a same-platform swap", async () => {
    const wrapper = await playing();
    mocks.containers = { gba: { ...mocks.container, name: "OTHER-GBA" } };
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99, platform: "gba" });
    await flushPromises();
    expect(vmOf(wrapper).container?.name).toBe("WEBSTATION-DEV");
  });

  it("times a swap another tab started from its first push", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    try {
      vi.setSystemTime(new Date("2026-12-08T12:00:00Z"));
      const wrapper = await playing();
      mocks.fetchSessionStatus.mockClear();
      // No request from this tab: only the pushes tell of the swap.
      swapPhase({ phase: "saving" });
      await flushPromises();
      await vmOf(wrapper).handleSessionStatus({
        status: "active",
        platform: "gba",
      });
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
      expect(mocks.snackbar.error).not.toHaveBeenCalled();
      // With every later push and answer lost, it still settles.
      vi.setSystemTime(Date.now() + 14 * 60 * 1000);
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
      mocks.releaseSession.mockResolvedValue(true);
      await vmOf(wrapper).performStop();
      expect(mocks.releaseSession).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not move the page for a push after the view is gone", async () => {
    const wrapper = await playing();
    wrapper.unmount();
    mocks.router.replace.mockClear();
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(mocks.router.replace).not.toHaveBeenCalled();
  });

  it("drops an answer for a claim that has since changed", async () => {
    const wrapper = await playing();
    let answer!: (value: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const swap = vmOf(wrapper).handleSwapGame(99);
    endSession({ platform: "gba", container: "WEBSTATION-DEV" });
    await flushPromises();
    mocks.getRom.mockClear();
    mocks.router.replace.mockClear();
    answer({
      data: {
        status: "ok",
        platform: "gba",
        container: "c",
        rom_id: 99,
        rom_name: "x",
      },
    });
    await swap;
    await flushPromises();
    expect(mocks.getRom).not.toHaveBeenCalled();
    expect(mocks.router.replace).not.toHaveBeenCalled();
  });

  it("disables the exit dialog's stop buttons while a swap runs", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    await vmOf(wrapper).openExitDialog();
    await flushPromises();
    // The shallow mount renders no named slots, so read the dialog's footer
    // through its own slot function.
    const dialog = wrapper
      .findAllComponents({ name: "RDialog" })
      .find((d) => d.props("modelValue") === true);
    expect(dialog).toBeTruthy();
    const footer = (
      dialog!.vm.$slots as Record<string, (() => unknown[]) | undefined>
    ).footer!();
    const buttons = flattenVNodes(footer).filter(
      (v) => (v.props as Record<string, unknown> | null)?.onClick,
    );
    const byHandler = (fn: unknown) =>
      buttons.find((v) => (v.props as Record<string, unknown>).onClick === fn);
    const vm = vmOf(wrapper);
    expect(
      (byHandler(vm.exitWithoutSaving)!.props as Record<string, unknown>)
        .disabled,
    ).toBe(true);
    expect(
      (byHandler(vm.exitSaveAndQuit)!.props as Record<string, unknown>)
        .disabled,
    ).toBe(true);
  });

  it("holds a route leave in the exit dialog while a swap runs", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    expect(mocks.leaveGuard).toBeTypeOf("function");
    expect(mocks.leaveGuard!({ fullPath: "/home" })).toBe(false);
    await flushPromises();
    expect(vmOf(wrapper).exitDialogOpen).toBe(true);
    mocks.releaseSession.mockClear();
    mocks.saveAndExit.mockClear();
    await vmOf(wrapper).exitSaveAndQuit();
    await vmOf(wrapper).exitWithoutSaving();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
    expect(mocks.saveAndExit).not.toHaveBeenCalled();
    expect(mocks.router.push).not.toHaveBeenCalledWith("/home");
  });

  it("goes back to the game now running after a swap", async () => {
    const wrapper = await playing();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    mocks.router.push.mockClear();
    vmOf(wrapper).backToRom();
    expect(mocks.router.push).toHaveBeenCalledWith({
      name: "rom",
      params: { rom: 99 },
    });
  });

  it("leaves to the new game from an exit dialog open when the swap landed", async () => {
    mocks.saveAndExit.mockResolvedValue({ released: true, saved: true });
    mocks.releaseSession.mockResolvedValue(true);
    for (const leave of ["exitSaveAndQuit", "exitWithoutSaving"] as const) {
      const wrapper = await playing();
      swapPhase({ phase: "saving" });
      await vmOf(wrapper).openExitDialog();
      mocks.getRom.mockResolvedValue({ data: romWith([]) });
      swapPhase({ phase: "ready", rom_id: 99 });
      await flushPromises();
      mocks.router.push.mockClear();
      await vmOf(wrapper)[leave]();
      await flushPromises();
      expect(mocks.router.push).toHaveBeenCalledWith({
        name: "rom",
        params: { rom: 99 },
      });
      wrapper.unmount();
      mocks.route.params.rom = "3";
    }
  });

  it("ignores a progress push that trails the answer of a finished swap", async () => {
    const wrapper = await playing();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    mocks.swapGame.mockResolvedValue({
      data: {
        status: "ok",
        platform: "gba",
        container: "c",
        rom_id: 99,
        rom_name: "x",
      },
    });
    await vmOf(wrapper).handleSwapGame(99);
    await flushPromises();
    // The answer beat its own pushes.
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "launching", rom_id: 99 });
    await flushPromises();
    const overlay = wrapper.find(".r-stream__swap-overlay");
    expect(overlay.exists() ? overlay.text() : "").not.toMatch(
      /swap-phase-(saving|launching)/,
    );
    mocks.releaseSession.mockResolvedValue(true);
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).toHaveBeenCalled();
  });

  it("looks for the room at once when the old platform ends mid-swap", async () => {
    const wrapper = await playing();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    mocks.swapGame.mockRejectedValue(timeoutError());
    mocks.fetchSessionStatus.mockImplementation((platform: string) =>
      Promise.resolve({ status: "active", platform }),
    );
    await vmOf(wrapper).handleSwapGame(99, "snes");
    await flushPromises();
    await vmOf(wrapper).handleSessionStatus({
      status: "ended",
      platform: "gba",
    });
    await flushPromises();
    expect(mocks.fetchSessionStatus).toHaveBeenCalledWith(
      "snes",
      CLAIM.claimed_at,
    );
    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
    mocks.releaseSession.mockResolvedValue(true);
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession.mock.calls.at(-1)![0]).toBe("snes");
  });

  it("keeps waiting when the old platform ends but the new one is not up yet", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    mocks.fetchSessionStatus.mockResolvedValue({
      status: "ended",
      platform: "snes",
    });
    void vmOf(wrapper).handleSwapGame(99, "snes");
    await flushPromises();
    await vmOf(wrapper).handleSessionStatus({
      status: "ended",
      platform: "gba",
    });
    await flushPromises();
    expect(vmOf(wrapper).playerState).toBe("playing");
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-saving",
    );
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
  });

  it("ends the session on an admin kill naming the platform the swap heads to", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(99, "snes");
    await flushPromises();
    endSession({ platform: "snes", container: "WEBSTATION-DEV" });
    await flushPromises();
    expect(vmOf(wrapper).playerState).toBe("exited");
    expect(vmOf(wrapper).endedDialogOpen).toBe(true);
  });

  it("sends no swap without a claim and closes the picker", async () => {
    const wrapper = await playing();
    await vmOf(wrapper).openGameSwap();
    endSession({ platform: "gba", container: "WEBSTATION-DEV" });
    await flushPromises();
    // The session ending closes the picker.
    expect(vmOf(wrapper).showGameSwap).toBe(false);
    vmOf(wrapper).showGameSwap = true;
    mocks.swapGame.mockClear();
    await vmOf(wrapper).handleSwapGame(99);
    expect(mocks.swapGame).not.toHaveBeenCalled();
    expect(vmOf(wrapper).showGameSwap).toBe(false);
  });

  it("does not claim the game keeps running after a card failure stopped it", async () => {
    // The memory-card path stops the old game, then pushes failed with no rom.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "failed" });
      vi.advanceTimersByTime(3100);
      mocks.snackbar.error.mockClear();
      mocks.swapGame.mockRejectedValue(
        axiosError(409, { detail: "That game is no longer in the collection" }),
      );
      await vmOf(wrapper).handleSwapGame(98);
      vi.advanceTimersByTime(3100);
      expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
      expect(mocks.snackbar.error).toHaveBeenCalledWith(
        "play.swap-game-failed",
        { timeout: 6000 },
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("trusts a saving push over an earlier guess that no game runs", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      // A lost swap leaves the room unknown.
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99);
      vi.setSystemTime(Date.now() + 14 * 60 * 1000);
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      mocks.snackbar.error.mockClear();
      vi.setSystemTime(Date.now() + 60 * 1000);
      // Another tab's swap saves first, so a game was running.
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "failed" });
      vi.advanceTimersByTime(3100);
      expect(mocks.snackbar.error).toHaveBeenCalledWith(
        "play.swap-game-failed",
        { timeout: 6000 },
      );
      expect(mocks.snackbar.error).not.toHaveBeenCalledWith(
        "play.swap-failed-launch",
        expect.anything(),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not settle a lost swap once the view is gone", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      let answer!: (v: unknown) => void;
      mocks.fetchSessionStatus.mockReturnValue(
        new Promise((r) => {
          answer = r;
        }),
      );
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99, "snes");
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      mocks.snackbar.error.mockClear();
      wrapper.unmount();
      answer({ status: "ended", platform: "snes" });
      await flushPromises();
      expect(mocks.snackbar.error).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the launch failure when it follows a 400 answer", async () => {
    // The 400 can come once the old game is out, so it stays neutral, and the
    // launch failure that follows is the sharper text.
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(400, { detail: "The save was refused" }),
    );
    await vmOf(wrapper).handleSwapGame(99);
    swapPhase({ phase: "failed", rom_id: 99 });
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenLastCalledWith(
      "play.swap-failed-launch",
      { timeout: 6000 },
    );
  });

  it("does not say the game keeps running on a 400 with no push seen", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockRejectedValue(
      axiosError(400, { detail: "The save was refused" }),
    );
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      await vmOf(wrapper).handleSwapGame(99);
      vi.advanceTimersByTime(3100);
    } finally {
      vi.useRealTimers();
    }
    expect(mocks.snackbar.error).toHaveBeenCalledTimes(1);
    expect(mocks.snackbar.error).toHaveBeenCalledWith("play.swap-game-failed", {
      timeout: 6000,
    });
  });

  it("settles a lost swap when the safety timer fires during an early read", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    try {
      vi.setSystemTime(new Date("2026-12-08T12:00:00Z"));
      const wrapper = await playing();
      let answer!: (v: unknown) => void;
      mocks.fetchSessionStatus.mockReturnValue(
        new Promise((r) => {
          answer = r;
        }),
      );
      mocks.swapGame.mockRejectedValue(timeoutError());
      await vmOf(wrapper).handleSwapGame(99, "snes");
      // The old platform ends, so an early read of the new one starts.
      await vmOf(wrapper).handleSessionStatus({
        status: "ended",
        platform: "gba",
      });
      // The safety deadline passes while that read is still out.
      vi.setSystemTime(Date.now() + 14 * 60 * 1000);
      vi.advanceTimersByTime(14 * 60 * 1000);
      answer({ status: "ended", platform: "snes" });
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
      mocks.releaseSession.mockResolvedValue(true);
      await vmOf(wrapper).performStop();
      expect(mocks.releaseSession).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("ends a session that died mid-swap once the request settled", async () => {
    const wrapper = await playing();
    // The request timed out, so only the pushes or a status read can end it.
    mocks.swapGame.mockRejectedValue(timeoutError());
    await vmOf(wrapper).handleSwapGame(99, "gba");
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(true);
    await vmOf(wrapper).handleSessionStatus({
      status: "ended",
      platform: "gba",
    });
    await flushPromises();
    expect(vmOf(wrapper).playerState).toBe("exited");
    expect(vmOf(wrapper).endedDialogOpen).toBe(true);
    expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
  });

  it("ends a session that died mid-swap once the backend's ceiling passed", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date("2026-12-08T12:00:00Z"));
      const wrapper = await playing();
      // Another tab's swap: the target platform is unknown here.
      swapPhase({ phase: "saving" });
      vi.setSystemTime(Date.now() + 13 * 60 * 1000);
      await vmOf(wrapper).handleSessionStatus({
        status: "ended",
        platform: "gba",
      });
      await flushPromises();
      expect(vmOf(wrapper).playerState).toBe("exited");
    } finally {
      vi.useRealTimers();
    }
  });

  it("ignores a status read for its own platform while its request is out", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(99, "gba");
    await flushPromises();
    await vmOf(wrapper).handleSessionStatus({
      status: "ended",
      platform: "gba",
    });
    await flushPromises();
    expect(vmOf(wrapper).playerState).toBe("playing");
  });

  it("does not let an older swap's end finish a newer one", async () => {
    const wrapper = await playing();
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "launching", rom_id: 99 });
    swapPhase({ phase: "failed", rom_id: 99 });
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    mocks.snackbar.error.mockClear();
    // A late end of the first swap names the other game. The backend sends
    // one ending push per swap, so only one is fired.
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-launching",
    );
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("ignores a bare end that trails the previous swap before the next pushes", async () => {
    const wrapper = await playing();
    // The save step failed: the answer beats its bare `failed` push.
    mocks.swapGame.mockRejectedValueOnce(
      axiosError(502, { detail: "The broker failed the swap" }),
    );
    await vmOf(wrapper).handleSwapGame(99);
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    mocks.snackbar.error.mockClear();
    swapPhase({ phase: "failed" });
    await flushPromises();
    expect(mocks.snackbar.error).not.toHaveBeenCalled();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-saving",
    );
    mocks.releaseSession.mockClear();
    await vmOf(wrapper).performStop();
    expect(mocks.releaseSession).not.toHaveBeenCalled();
  });

  it("starts no swap while a save-and-exit is releasing the claim", async () => {
    const wrapper = await playing();
    let saved!: (v: unknown) => void;
    mocks.saveAndExit.mockReturnValue(
      new Promise((r) => {
        saved = r;
      }),
    );
    const exit = vmOf(wrapper).performSaveAndExit();
    await flushPromises();
    expect(vmOf(wrapper).stateActionBusy).toBe(true);
    mocks.swapGame.mockClear();
    await vmOf(wrapper).handleSwapGame(99);
    expect(mocks.swapGame).not.toHaveBeenCalled();
    saved({});
    await exit;
  });

  it("does not settle a swap at the safety timer while its request is out", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      vi.setSystemTime(new Date("2026-12-08T12:00:00Z"));
      mocks.swapGame.mockReturnValue(new Promise(() => {}));
      void vmOf(wrapper).handleSwapGame(99);
      await flushPromises();
      swapPhase({ phase: "saving" });
      vi.setSystemTime(Date.now() + 14 * 60 * 1000);
      vi.advanceTimersByTime(14 * 60 * 1000);
      await flushPromises();
      expect(mocks.snackbar.error).not.toHaveBeenCalled();
      mocks.releaseSession.mockClear();
      await vmOf(wrapper).performStop();
      expect(mocks.releaseSession).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("ignores an older swap's progress while this tab's request is out", async () => {
    const wrapper = await playing();
    mocks.swapGame.mockReturnValue(new Promise(() => {}));
    void vmOf(wrapper).handleSwapGame(98);
    await flushPromises();
    swapPhase({ phase: "launching", rom_id: 77 });
    await flushPromises();
    expect(wrapper.find(".r-stream__swap-overlay").text()).toContain(
      "play.swap-phase-saving",
    );
  });

  it("does not show the overlay again for an end that trails the swap", async () => {
    const wrapper = await playing();
    mocks.getRom.mockResolvedValue({ data: { ...romWith([]), id: 99 } });
    mocks.swapGame.mockResolvedValue({
      data: { rom_id: 99, platform: "gba", rom_name: "Zelda" },
    });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      await vmOf(wrapper).handleSwapGame(99);
      await flushPromises();
      vi.advanceTimersByTime(1600);
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
      swapPhase({ phase: "ready", rom_id: 99 });
      await flushPromises();
      expect(wrapper.find(".r-stream__swap-overlay").exists()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("loads the new game's details once when the push and the answer both land", async () => {
    const wrapper = await playing();
    mocks.getRom.mockClear();
    mocks.getRom.mockReturnValue(new Promise(() => {}));
    let answer!: (v: unknown) => void;
    mocks.swapGame.mockReturnValue(
      new Promise((r) => {
        answer = r;
      }),
    );
    const swap = vmOf(wrapper).handleSwapGame(99);
    swapPhase({ phase: "ready", rom_id: 99 });
    answer({ data: { rom_id: 99, platform: "gba", rom_name: "Zelda" } });
    await swap;
    await flushPromises();
    expect(mocks.getRom).toHaveBeenCalledTimes(1);
  });

  it("reports the swapped game to the presence heartbeat even without its details", async () => {
    await playing();
    mocks.getRom.mockRejectedValue(new Error("nope"));
    swapPhase({ phase: "ready", rom_id: 99, rom_name: "Zelda" });
    await flushPromises();
    expect(mocks.presenceRom?.()).toBe(99);
  });

  it("drops the old station's capabilities when the new platform has no entry", async () => {
    const wrapper = await playing();
    mocks.getRom.mockResolvedValue({ data: romWith([]) });
    mocks.fetchConfig.mockClear();
    // The config has no entry for the platform the swap moved to.
    mocks.containers = { n64: null };
    swapPhase({ phase: "ready", rom_id: 99, platform: "n64" });
    await flushPromises();
    expect(mocks.fetchConfig).toHaveBeenCalled();
    expect(vmOf(wrapper).container).toBeNull();
  });

  it("does not offer the game a swap moved to in the picker", async () => {
    const wrapper = await playing();
    mocks.getRom.mockReturnValue(new Promise(() => {}));
    swapPhase({ phase: "ready", rom_id: 99 });
    await flushPromises();
    await vmOf(wrapper).openGameSwap();
    await flushPromises();
    expect(propOf(wrapper.findComponent(GameSwapDialog), "currentRom")).toBe(
      99,
    );
  });

  it("starts no swap while a stop is releasing the claim", async () => {
    const wrapper = await playing();
    let release!: (v: boolean) => void;
    mocks.releaseSession.mockReturnValue(
      new Promise((r) => {
        release = r;
      }),
    );
    const stop = vmOf(wrapper).performStop();
    await flushPromises();
    expect(vmOf(wrapper).stateActionBusy).toBe(true);
    mocks.swapGame.mockClear();
    await vmOf(wrapper).handleSwapGame(99);
    expect(mocks.swapGame).not.toHaveBeenCalled();
    release(true);
    await stop;
  });

  it("shows no swap failure after the session ended", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const wrapper = await playing();
      swapPhase({ phase: "saving" });
      swapPhase({ phase: "failed" });
      endSession({ platform: "gba", container: "WEBSTATION-DEV" });
      await flushPromises();
      expect(vmOf(wrapper).playerState).toBe("exited");
      vi.advanceTimersByTime(3100);
      expect(mocks.snackbar.error).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("names the loaded game again after swapping back to it", async () => {
    const wrapper = await playing();
    mocks.getRom.mockRejectedValue(new Error("nope"));
    swapPhase({ phase: "ready", rom_id: 99, rom_name: "Zelda" });
    await flushPromises();
    expect(vmOf(wrapper).title).toBe("Zelda");
    swapPhase({ phase: "saving" });
    swapPhase({ phase: "ready", rom_id: 3, rom_name: null });
    await flushPromises();
    expect(vmOf(wrapper).title).toBe(romWith([]).name);
    expect(wrapper.find(".r-stream__bar-title").text()).toBe(romWith([]).name);
  });

  it("hides the old game's discs while the new game's details are missing", async () => {
    mocks.capabilities = { supportsDiscSwap: true, hasManualDiscSwap: true };
    const wrapper = await launch({
      picker: false,
      files: [
        romFileFixture({ id: 301, file_name: "Pool (Disc 1).cue" }),
        romFileFixture({ id: 302, file_name: "Pool (Disc 1).bin" }),
        romFileFixture({ id: 303, file_name: "Pool (Disc 2).cue" }),
        romFileFixture({ id: 304, file_name: "Pool (Disc 2).bin" }),
        romFileFixture({ id: 305, file_name: "Pool.m3u" }),
      ],
    });
    await vmOf(wrapper).onPlay();
    await launchReady();
    await flushPromises();
    expect(vmOf(wrapper).canSwapDisc).toBe(true);
    mocks.getRom.mockRejectedValue(new Error("nope"));
    swapPhase({ phase: "ready", rom_id: 99, rom_name: "Zelda" });
    await flushPromises();
    expect(vmOf(wrapper).canSwapDisc).toBe(false);
    expect(vmOf(wrapper).showManualDiscHint).toBe(false);
  });

  it("puts the tab title back after the route follows a swap", async () => {
    const wrapper = await playing();
    mocks.getRom.mockRejectedValue(new Error("nope"));
    // The router guard resets the title on a path change.
    mocks.router.replace.mockImplementation(() => {
      document.title = "RomM";
      return Promise.resolve();
    });
    swapPhase({ phase: "ready", rom_id: 99, rom_name: "Zelda" });
    await flushPromises();
    expect(mocks.router.replace).toHaveBeenCalled();
    expect(document.title).toBe("play.page-title");
    expect(vmOf(wrapper).title).toBe("Zelda");
    mocks.router.replace.mockReset();
  });

  it("titles the page with the new game even when its details fail to load", async () => {
    const wrapper = await playing();
    mocks.getRom.mockRejectedValue(new Error("nope"));
    swapPhase({ phase: "ready", rom_id: 99, rom_name: "Zelda" });
    await flushPromises();
    expect(vmOf(wrapper).title).toBe("Zelda");
  });
});
