import { flushPromises, mount } from "@vue/test-utils";
import mitt from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, reactive } from "vue";
import type { ScanStats } from "@/__generated__";
import collectionApi from "@/services/api/collection";
import platformApi from "@/services/api/platform";
import taskApi from "@/services/api/task";
import storeCollections from "@/stores/collections";
import storePlatforms, { type Platform } from "@/stores/platforms";
import storeRoms, { type SimpleRom } from "@/stores/roms";
import storeScanning from "@/stores/scanning";
import type { Events } from "@/types/emitter";
import { collectionFixture } from "@/utils/collection.fixtures";
import { platformFixture } from "@/utils/platform.fixtures";
import { romFixture } from "@/utils/rom.fixtures";
import { installScanLifecycle } from "./index";

// Minimal socket stand-in: records handlers so tests can fire events, and
// stays "connected" so `useSocketEvent` never tries to dial out.
const handlers = new Map<string, (payload: unknown) => void>();
vi.mock("@/services/socket", () => ({
  default: {
    connected: true,
    connect: vi.fn(),
    on: (event: string, handler: (payload: unknown) => void) => {
      handlers.set(event, handler);
    },
    off: vi.fn(),
  },
}));

vi.mock("@/services/api/task", () => ({
  default: { getTaskStatus: vi.fn() },
}));

// Platform lookups are incidental here: `getPlatform` for platforms the
// scanning store doesn't know yet, `getPlatforms` for the post-scan reconcile.
vi.mock("@/services/api/platform", () => ({
  default: {
    getPlatform: vi.fn(() => Promise.resolve({ data: { id: 1 } })),
    getPlatforms: vi.fn(() => Promise.resolve({ data: [] })),
  },
}));

vi.mock("@/services/api/collection", () => ({
  default: {
    getCollections: vi.fn(() => Promise.resolve({ data: [] })),
    getSmartCollections: vi.fn(() => Promise.resolve({ data: [] })),
  },
}));

// Reactive so the composable's `watch` on `authStore.user` fires when the
// user arrives after install, which is the real flow: AppLayout installs
// while /users/me is still in flight.
const authState = reactive({
  user: { id: 1, oauth_scopes: ["tasks.run"] } as {
    id: number;
    oauth_scopes: string[];
  } | null,
});
vi.mock("@/stores/auth", () => ({
  default: () => authState,
}));

const getTaskStatus = vi.mocked(taskApi.getTaskStatus);

/** Outlast the handler's 100ms batching debounce for `scan:scanning_rom`. */
const drainRomBatch = () => new Promise((resolve) => setTimeout(resolve, 150));

function platform(overrides: Partial<Platform> = {}): Platform {
  return platformFixture({
    slug: "n64",
    name: "Nintendo 64",
    rom_count: 2,
    ...overrides,
  });
}

function simpleRom(overrides: Partial<SimpleRom> = {}): SimpleRom {
  return romFixture({ id: 1, name: "Game", platform_id: 1, ...overrides });
}

function scanningRom(
  id: number,
  isNew: boolean,
  extra: Partial<SimpleRom> = {},
) {
  return {
    id,
    platform_id: 1,
    platform_fs_slug: "n64",
    platform_display_name: "Nintendo 64",
    is_new: isNew,
    ...extra,
  };
}

function makeStats(overrides: Partial<ScanStats> = {}): ScanStats {
  return {
    total_platforms: 0,
    total_roms: 0,
    scanned_platforms: 0,
    new_platforms: 0,
    identified_platforms: 0,
    scanned_roms: 0,
    new_roms: 0,
    identified_roms: 0,
    scanned_firmware: 0,
    new_firmware: 0,
    updated_roms: 0,
    new_files: 0,
    ...overrides,
  };
}

function runningScanTask(stats: ScanStats | null) {
  return {
    task_name: "scan_platforms",
    task_id: "job-1",
    status: "started",
    task_type: "scan",
    created_at: null,
    enqueued_at: null,
    started_at: null,
    ended_at: null,
    meta: { scan_stats: stats },
  };
}

// The lifecycle uses `inject` and `onScopeDispose`, so it needs a host
// component instance.

const emitter = mitt<Events>();

function install() {
  mount(
    defineComponent({
      setup() {
        installScanLifecycle();
        return () => null;
      },
    }),
    { global: { provide: { emitter } } },
  );
}

function fire(event: string, payload: unknown) {
  handlers.get(event)?.(payload);
}

describe("installScanLifecycle", () => {
  beforeEach(() => {
    handlers.clear();
    getTaskStatus.mockReset();
    getTaskStatus.mockResolvedValue({ data: [] } as never);
    authState.user = { id: 1, oauth_scopes: ["tasks.run"] };
  });

  it("treats a stats event as proof a scan is running", () => {
    install();
    const scanning = storeScanning();
    expect(scanning.scanning).toBe(false);

    fire("scan:update_stats", makeStats({ scanned_roms: 12 }));

    expect(scanning.scanning).toBe(true);
    expect(scanning.scanStats.scanned_roms).toBe(12);
  });

  it("keeps null counts and still ends the scan for a user with hidden entries", () => {
    install();
    const scanning = storeScanning();
    const hidden = Object.fromEntries(
      Object.keys(makeStats()).map((key) => [key, null]),
    );

    fire("scan:update_stats", hidden);
    expect(scanning.scanning).toBe(true);
    expect(scanning.scanStats.scanned_roms).toBeNull();

    fire("scan:done", hidden);
    expect(scanning.scanning).toBe(false);
    expect(scanning.scanStats.total_roms).toBeNull();
  });

  it.each([
    ["scan:done", makeStats()],
    ["scan:done_ko", "disk gone"],
  ])("toasts %s only in the tab that started the scan", (event, payload) => {
    const shown = vi.fn();
    emitter.on("snackbarShow", shown);
    install();
    const scanning = storeScanning();

    scanning.setScanning(true);
    fire(event, payload);
    expect(shown).not.toHaveBeenCalled();

    scanning.setScanning(true);
    scanning.startedInThisTab = true;
    fire(event, payload);
    expect(shown).toHaveBeenCalledOnce();
    expect(scanning.startedInThisTab).toBe(false);

    emitter.off("snackbarShow", shown);
  });

  it("re-reads the virtual collections when the scan settles", () => {
    const collections = storeCollections();
    const refresh = vi
      .spyOn(collections, "refreshVirtualCollections")
      .mockResolvedValue([]);
    install();

    fire("scan:done", makeStats({ scanned_roms: 100 }));

    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("re-reads the collections, whose sizes a scan can change", async () => {
    const collections = storeCollections();
    collections.setCollections([
      collectionFixture({ id: 1, fs_size_bytes: 10 }),
    ]);
    vi.mocked(collectionApi.getCollections).mockResolvedValueOnce({
      data: [collectionFixture({ id: 1, fs_size_bytes: 20 })],
    } as Awaited<ReturnType<typeof collectionApi.getCollections>>);
    vi.mocked(collectionApi.getSmartCollections).mockClear();
    install();

    fire("scan:done", makeStats());
    await flushPromises();

    expect(collections.allCollections[0]?.fs_size_bytes).toBe(20);
    expect(collectionApi.getSmartCollections).toHaveBeenCalledOnce();
  });

  it("counts only the ROMs a scan added toward the platform's games", async () => {
    install();
    const platforms = storePlatforms();
    platforms.set([platform()]);

    fire("scan:scanning_rom", scanningRom(1, false));
    fire("scan:scanning_rom", scanningRom(2, false));
    fire("scan:scanning_rom", scanningRom(3, true));
    fire("scan:scanning_rom", scanningRom(3, true));
    await drainRomBatch();

    expect(platforms.get(1)?.rom_count).toBe(3);
  });

  it("counts a new ROM once when a platform event rebuilds the live log", async () => {
    install();
    const platforms = storePlatforms();
    platforms.set([platform()]);
    const newRom = scanningRom(3, true);

    fire("scan:scanning_rom", newRom);
    await drainRomBatch();
    fire("scan:scanning_platform", {
      id: 1,
      name: "Nintendo 64",
      display_name: "Nintendo 64",
      slug: "n64",
      fs_slug: "n64",
      is_identified: true,
      new_firmware_count: 0,
    });
    fire("scan:scanning_rom", newRom);
    await drainRomBatch();

    expect(platforms.get(1)?.rom_count).toBe(3);
  });

  it("applies the last ROM batch before reconciling counts on scan:done", async () => {
    vi.mocked(platformApi.getPlatforms).mockResolvedValueOnce({
      data: [platform({ rom_count: 3 })],
    } as never);
    install();
    const platforms = storePlatforms();
    platforms.set([platform()]);

    fire("scan:scanning_rom", scanningRom(3, true));
    fire("scan:done", makeStats());
    await drainRomBatch();

    expect(platforms.get(1)?.rom_count).toBe(3);
  });

  it("reconciles against a list read after the scan, not one already loading", async () => {
    let answerStale = () => {};
    vi.mocked(platformApi.getPlatforms)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answerStale = () =>
              resolve({ data: [platform({ rom_count: 2 })] } as never);
          }),
      )
      .mockResolvedValueOnce({
        data: [platform({ rom_count: 5 })],
      } as never);
    install();
    const platforms = storePlatforms();
    void platforms.fetchPlatforms();

    fire("scan:done", makeStats());
    answerStale();
    await flushPromises();

    expect(platformApi.getPlatforms).toHaveBeenCalledTimes(2);
    expect(platforms.get(1)?.rom_count).toBe(5);
  });

  it("counts a new ROM once when a scan fails with its next emit queued", async () => {
    install();
    const platforms = storePlatforms();
    platforms.set([platform()]);

    fire("scan:scanning_rom", scanningRom(3, true));
    await drainRomBatch();
    fire("scan:scanning_rom", scanningRom(3, true));
    fire("scan:done_ko", "disk gone");
    await drainRomBatch();

    expect(platforms.get(1)?.rom_count).toBe(3);
  });

  it("puts only the ROMs a scan added at the top of the recent list", async () => {
    install();
    const roms = storeRoms();
    roms.setRecentRoms([simpleRom({ name: "Old" })]);

    fire("scan:scanning_rom", scanningRom(1, false, { name: "Rescanned" }));
    fire("scan:scanning_rom", scanningRom(2, false));
    fire("scan:scanning_rom", scanningRom(3, true));
    await drainRomBatch();

    expect(roms.recentRoms.map((r) => r.id)).toEqual([3, 1]);
    expect(roms.recentRoms[1]?.name).toBe("Rescanned");
  });

  it("reconciles with a running scan job on install", async () => {
    getTaskStatus.mockResolvedValue({
      data: [runningScanTask(makeStats({ scanned_roms: 40, total_roms: 100 }))],
    } as never);

    install();
    await flushPromises();

    const scanning = storeScanning();
    expect(scanning.scanning).toBe(true);
    expect(scanning.scanStats.scanned_roms).toBe(40);
    expect(scanning.scanStats.total_roms).toBe(100);
  });

  it("reconciles once the user arrives after install", async () => {
    // The real flow: AppLayout installs while /users/me is still in flight,
    // so `user` is null at install and the watch has to catch the arrival.
    authState.user = null;
    getTaskStatus.mockResolvedValue({
      data: [runningScanTask(makeStats({ scanned_roms: 7 }))],
    } as never);

    install();
    await flushPromises();
    expect(getTaskStatus).not.toHaveBeenCalled();

    authState.user = { id: 1, oauth_scopes: ["tasks.run"] };
    await flushPromises();

    expect(getTaskStatus).toHaveBeenCalledTimes(1);
    const scanning = storeScanning();
    expect(scanning.scanning).toBe(true);
    expect(scanning.scanStats.scanned_roms).toBe(7);
  });

  it("stays idle when no scan job is running", async () => {
    getTaskStatus.mockResolvedValue({
      data: [{ ...runningScanTask(makeStats()), status: "finished" }],
    } as never);

    install();
    await flushPromises();

    expect(storeScanning().scanning).toBe(false);
  });

  it("skips the reconcile without the tasks.run scope", async () => {
    authState.user = { id: 1, oauth_scopes: ["platforms.write"] };

    install();
    await flushPromises();

    expect(getTaskStatus).not.toHaveBeenCalled();
    expect(storeScanning().scanning).toBe(false);
  });

  it("does not resurrect a scan that ended while the reconcile was in flight", async () => {
    let resolveStatus!: (value: unknown) => void;
    getTaskStatus.mockReturnValue(
      new Promise((resolve) => {
        resolveStatus = resolve;
      }) as never,
    );

    install();
    fire("scan:done", makeStats({ scanned_roms: 100 }));
    resolveStatus({ data: [runningScanTask(makeStats({ scanned_roms: 40 }))] });
    await flushPromises();

    const scanning = storeScanning();
    expect(scanning.scanning).toBe(false);
    expect(scanning.scanStats.scanned_roms).toBe(100);
  });

  it("lets live stats win over the job's snapshot", async () => {
    let resolveStatus!: (value: unknown) => void;
    getTaskStatus.mockReturnValue(
      new Promise((resolve) => {
        resolveStatus = resolve;
      }) as never,
    );

    install();
    fire("scan:update_stats", makeStats({ scanned_roms: 90 }));
    resolveStatus({ data: [runningScanTask(makeStats({ scanned_roms: 40 }))] });
    await flushPromises();

    expect(storeScanning().scanStats.scanned_roms).toBe(90);
  });
});
