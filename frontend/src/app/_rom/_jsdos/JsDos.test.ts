import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { saveSyncMocks } from "@/app/test-utils/deviceSaveSync";
import type { JsDosOptions, JsDosProps } from "@/app/types/js-dos";
import JsDos from "./JsDos.page.vue";

const mocks = vi.hoisted(() => ({
  flushPlaySession: vi.fn(),
  getRom: vi.fn(),
  loadRuntime: vi.fn(),
  locationReload: vi.fn(),
  locationReplace: vi.fn(),
  playSessionStart: vi.fn(),
  routerReplace: vi.fn(() => Promise.resolve()),
  confirm: vi.fn(),
  galleryRom: null as Record<string, unknown> | null,
  jsDosBundleFileIds: vi.fn((): number[] => []),
  routeLeaveGuard: null as ((to: { fullPath: string }) => unknown) | null,
  setPlaying: vi.fn(),
  setStageActive: vi.fn(),
  snackbarError: vi.fn(),
  userId: 7,
}));

vi.mock("vue-i18n");

vi.mock("vue-router", () => ({
  onBeforeRouteLeave: (guard: (to: { fullPath: string }) => unknown) => {
    mocks.routeLeaveGuard = guard;
  },
  useRoute: () => ({ params: { rom: "1" } }),
  useRouter: () => ({ replace: mocks.routerReplace }),
}));

vi.mock("@/app/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform" },
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/app/stores/auth", () => ({
  default: () => ({ user: { id: mocks.userId } }),
}));

vi.mock("@/app/stores/playing", () => ({
  default: () => ({
    setPlaying: mocks.setPlaying,
    setStageActive: mocks.setStageActive,
  }),
}));

vi.mock("@/app/stores/roms", () => ({
  default: () => ({ getDetailedRom: () => null }),
}));

vi.mock("@/app/utils", () => ({
  getDownloadPath: ({ fileIDs }: { fileIDs: number[] }) =>
    `/api/roms/1/content/game.jsdos?file_ids=${fileIDs.join(",")}`,
  jsDosBundleFileIds: mocks.jsDosBundleFileIds,
}));

vi.mock("@/app/components/shared/GameCover.vue", () => ({
  default: { template: "<div />" },
}));

vi.mock("@/app/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
}));

vi.mock("@/app/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
}));

vi.mock("@/app/composables/usePageTitle", () => ({
  usePageTitle: vi.fn(),
}));

vi.mock("@/app/composables/usePlaySession", () => ({
  usePlaySession: () => ({
    start: mocks.playSessionStart,
    flush: mocks.flushPlaySession,
  }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.snackbarError }),
}));

vi.mock("@/app/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => mocks.galleryRom }),
}));

// The sync logic has its own suite.
vi.mock(
  "@/app/_rom/Player/saveSync",
  () => import("@/app/test-utils/deviceSaveSync"),
);

// The runtime is a document-level singleton with its own suite; here it only
// has to say which base the emulator payloads follow.
vi.mock("@/app/_rom/_jsdos/jsDosRuntime", () => ({
  loadJsDosRuntime: mocks.loadRuntime,
}));

const rom = {
  id: 1,
  name: "Windows Game",
  fs_name_no_ext: "Windows Game",
  platform_id: 2,
  platform_slug: "win9x",
  rom_user: { status: null },
};

// The runtime is mocked, so any base will do as long as the payloads follow it.
const LOCAL_BASE = "/assets/jsdos";
const CDN_BASE = "https://cdn.example/js-dos/dist";

// The launch needs SharedArrayBuffer for the threaded DOSBox-X build, and a
// document that has it is one the reload no longer has to produce.
function setIsolated(isolated: boolean) {
  vi.stubGlobal("crossOriginIsolated", isolated);
  vi.stubGlobal("SharedArrayBuffer", isolated ? ArrayBuffer : undefined);
}

beforeEach(() => {
  vi.stubGlobal("location", {
    ...window.location,
    reload: mocks.locationReload,
    replace: mocks.locationReplace,
  });
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  sessionStorage.clear();
  setIsolated(true);
  mocks.loadRuntime.mockResolvedValue(LOCAL_BASE);
  mocks.galleryRom = null;
  mocks.jsDosBundleFileIds.mockReset().mockReturnValue([]);
  mocks.routeLeaveGuard = null;
  mocks.userId = 7;
  mocks.confirm.mockResolvedValue(false);
  mocks.getRom.mockResolvedValue({ data: rom });
  saveSyncMocks.prepare.mockReset().mockResolvedValue([]);
  saveSyncMocks.capture.mockReset().mockResolvedValue(undefined);
  saveSyncMocks.push.mockReset().mockResolvedValue(true);
  saveSyncMocks.pushOnUnload.mockReset();
  delete window.Dos;
});

function mountView(): VueWrapper {
  return mount(JsDos, {
    global: {
      stubs: {
        RButton: {
          name: "RButton",
          props: ["to"],
          emits: ["click"],
          template: "<button @click=\"$emit('click')\"><slot /></button>",
        },
        RCard: { template: "<div><slot /></div>" },
        RSpinner: true,
        RSwitch: true,
      },
    },
  });
}

// The runtime script defines `Dos` once it has loaded, so the stub lands
// after the mount has injected it.
async function mountPlayer(handle: JsDosProps): Promise<VueWrapper> {
  const wrapper = mountView();
  await flushPromises();
  window.Dos = vi.fn(
    (_element: HTMLDivElement, _options: Partial<JsDosOptions>) => handle,
  );
  await wrapper.get(".r-player__play").trigger("click");
  await flushPromises();
  return wrapper;
}

function optionsOf(): Partial<JsDosOptions> {
  return vi.mocked(window.Dos!).mock.calls[0]![1];
}

function makeHandle(saveResult = true) {
  return {
    save: vi.fn().mockResolvedValue(saveResult),
    setNoCloud: vi.fn(),
    stop: vi.fn(() => new Promise<void>(() => undefined)),
  };
}

describe("JsDos runtime loading", () => {
  it("starts loading the runtime alongside the ROM payload", async () => {
    mountView();
    await flushPromises();

    expect(mocks.loadRuntime).toHaveBeenCalled();
  });

  it("points the emulator payloads at whichever base served the runtime", async () => {
    mocks.loadRuntime.mockResolvedValue(CDN_BASE);
    const wrapper = await mountPlayer(makeHandle());

    expect(optionsOf().pathPrefix).toBe(`${CDN_BASE}/emulators/`);
    wrapper.unmount();
  });

  it("downloads only the bundle file of a folder ROM", async () => {
    mocks.jsDosBundleFileIds.mockReturnValue([42]);
    const wrapper = await mountPlayer(makeHandle());

    expect(mocks.jsDosBundleFileIds).toHaveBeenCalledWith(rom);
    expect(optionsOf().url).toContain("file_ids=42");
    wrapper.unmount();
  });

  it("reports a runtime that never arrived", async () => {
    mocks.loadRuntime.mockRejectedValue(new Error("network"));
    const wrapper = mountView();
    await flushPromises();

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.stream-error-generic",
    );
    expect(mocks.setPlaying).not.toHaveBeenCalledWith(true);
    wrapper.unmount();
  });
});

// Threaded DOSBox-X needs SharedArrayBuffer, which only a cross-origin
// isolated document exposes, and an SPA navigation reaches the view without
// one. See useIsolatedLaunch.
describe("JsDos isolated launch", () => {
  function setSecureContext(secure: boolean) {
    vi.stubGlobal("isSecureContext", secure);
  }

  it("reloads into an isolated document instead of booting without one", async () => {
    setIsolated(false);
    setSecureContext(true);
    const wrapper = mountView();
    await flushPromises();
    window.Dos = vi.fn();

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(window.Dos).not.toHaveBeenCalled();
    expect(mocks.locationReload).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem("player:1:jsdos:launch")).toBe("true");
    wrapper.unmount();
  });

  it("boots straight away on the other side of the reload", async () => {
    sessionStorage.setItem("player:1:jsdos:launch", "true");
    const handle = makeHandle();
    const factory = vi.fn(() => handle);
    window.Dos = factory;
    const wrapper = mountView();
    await flushPromises();

    expect(factory).toHaveBeenCalledOnce();
    expect(mocks.playSessionStart).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("reports the context when no reload can produce one", async () => {
    setIsolated(false);
    setSecureContext(false);
    const wrapper = mountView();
    await flushPromises();
    window.Dos = vi.fn();

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(mocks.locationReload).not.toHaveBeenCalled();
    expect(mocks.snackbarError).toHaveBeenCalledWith("play.https-required");
    wrapper.unmount();
  });
});

describe("JsDos player exit", () => {
  it("reports when the runtime defined no factory", async () => {
    const wrapper = mountView();
    await flushPromises();

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.stream-error-generic",
    );
    expect(mocks.setPlaying).not.toHaveBeenCalledWith(true);
    wrapper.unmount();
  });

  it("uses the gallery seed for back navigation while the ROM loads", async () => {
    mocks.galleryRom = rom;
    mocks.getRom.mockReturnValue(new Promise(() => undefined));
    const wrapper = mountView();
    await nextTick();

    const [, toRom, toPlatform] = wrapper.findAllComponents({
      name: "RButton",
    });

    expect(toRom!.props("to")).toEqual({ name: "rom", params: { rom: 1 } });
    expect(toPlatform!.props("to")).toEqual({
      name: "platform",
      params: { platform: 2 },
    });
    wrapper.unmount();
  });

  it("replaces the document after saving without awaiting stop", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(handle.save).toHaveBeenCalledOnce();
    expect(handle.stop).toHaveBeenCalledOnce();
    expect(mocks.locationReplace).toHaveBeenCalledWith("/rom/1");
    expect(mocks.routerReplace).not.toHaveBeenCalled();
    expect(mocks.flushPlaySession).toHaveBeenCalledOnce();
    wrapper.unmount();
    expect(handle.stop).toHaveBeenCalledOnce();
    expect(mocks.setPlaying).toHaveBeenLastCalledWith(false);
  });

  // A player document opened directly is cross-origin isolated, and the rest
  // of the app cannot embed third-party images under that policy.
  it("replaces an isolated document after saving", async () => {
    setIsolated(true);
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(handle.save).toHaveBeenCalledOnce();
    expect(mocks.locationReplace).toHaveBeenCalledWith("/rom/1");
    expect(mocks.routerReplace).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("lets a departure from the launch view through", async () => {
    setIsolated(false);
    const wrapper = mountView();
    await flushPromises();

    await expect(
      mocks.routeLeaveGuard?.({ fullPath: "/platform/2" }),
    ).resolves.toBe(true);
    expect(mocks.locationReplace).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("replaces an isolated document on departure from the launch view", async () => {
    const wrapper = mountView();
    await flushPromises();

    void mocks.routeLeaveGuard?.({ fullPath: "/platform/2" });
    await flushPromises();

    expect(mocks.locationReplace).toHaveBeenCalledWith("/platform/2");
    wrapper.unmount();
  });

  it("keeps the player open when the final save is not confirmed", async () => {
    const handle = makeHandle(false);
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.stream-save-unconfirmed",
    );
    expect(handle.stop).not.toHaveBeenCalled();
    expect(mocks.routerReplace).not.toHaveBeenCalled();
    expect(mocks.locationReplace).not.toHaveBeenCalled();
    expect(mocks.flushPlaySession).not.toHaveBeenCalled();
    expect(mocks.setPlaying).toHaveBeenLastCalledWith(true);
    expect(
      wrapper.get(".r-player__quit").attributes("disabled"),
    ).toBeUndefined();
    wrapper.unmount();
  });

  it("can discard recent changes and exit after a failed save", async () => {
    mocks.confirm.mockResolvedValue(true);
    const handle = makeHandle(false);
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(handle.stop).toHaveBeenCalledOnce();
    expect(mocks.flushPlaySession).toHaveBeenCalledOnce();
    expect(mocks.locationReplace).toHaveBeenCalledWith("/rom/1");
    wrapper.unmount();
    expect(mocks.setPlaying).toHaveBeenLastCalledWith(false);
  });

  it("keeps the player open when the final save fails", async () => {
    const handle = makeHandle();
    handle.save.mockRejectedValue(new Error("save failed"));
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.stream-save-unconfirmed",
    );
    expect(handle.stop).not.toHaveBeenCalled();
    expect(mocks.locationReplace).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("ignores a second quit while the final save is pending", async () => {
    let finishSave: ((saved: boolean) => void) | undefined;
    const handle = makeHandle();
    handle.save.mockReturnValue(
      new Promise<boolean>((resolve) => {
        finishSave = resolve;
      }),
    );
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    await wrapper.get(".r-player__quit").trigger("click");
    expect(handle.save).toHaveBeenCalledOnce();

    finishSave?.(true);
    await flushPromises();
    expect(mocks.locationReplace).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("ignores route departure while another final save is pending", async () => {
    let finishSave: ((saved: boolean) => void) | undefined;
    const handle = makeHandle();
    handle.save.mockReturnValue(
      new Promise<boolean>((resolve) => {
        finishSave = resolve;
      }),
    );
    const wrapper = await mountPlayer(handle);

    await wrapper.get(".r-player__quit").trigger("click");
    expect(mocks.routeLeaveGuard?.({ fullPath: "/platform/2" })).toBe(false);
    expect(handle.save).toHaveBeenCalledOnce();

    finishSave?.(true);
    await flushPromises();
    expect(mocks.locationReplace).toHaveBeenCalledOnce();
    expect(mocks.locationReplace).toHaveBeenCalledWith("/rom/1");
    wrapper.unmount();
  });

  it("saves before following a route departure", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);

    expect(mocks.routeLeaveGuard?.({ fullPath: "/platform/2" })).toBe(false);
    await flushPromises();

    expect(handle.save).toHaveBeenCalledOnce();
    expect(mocks.locationReplace).toHaveBeenCalledWith("/platform/2");
    wrapper.unmount();
  });

  it("only performs best-effort stop during unmount", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);

    wrapper.unmount();

    expect(handle.save).not.toHaveBeenCalled();
    expect(handle.stop).toHaveBeenCalledOnce();
    expect(mocks.setPlaying).toHaveBeenLastCalledWith(false);
  });

  it("warns before reloading while the game is running", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);
    const event = new Event("beforeunload", {
      cancelable: true,
    }) as BeforeUnloadEvent;

    window.dispatchEvent(event);

    expect(event.defaultPrevented).toBe(true);
    wrapper.unmount();
  });

  it("uses a stable browser-local save key scoped to the RomM user", async () => {
    const firstHandle = makeHandle();
    const firstWrapper = await mountPlayer(firstHandle);
    const firstOptions = vi.mocked(window.Dos!).mock.calls[0]![1];
    const firstKey = await firstOptions.fsChanges?.urlToKey?.(
      "/api/roms/1/content/renamed.jsdos",
    );
    firstWrapper.unmount();

    mocks.userId = 8;
    const secondHandle = makeHandle();
    const secondWrapper = await mountPlayer(secondHandle);
    const secondOptions = vi.mocked(window.Dos!).mock.calls[0]![1];
    const secondKey = await secondOptions.fsChanges?.urlToKey?.(
      "/api/roms/1/content/renamed-again.jsdos",
    );

    expect(firstKey).toBe("romm-user-7-rom-1.changes");
    expect(secondKey).toBe("romm-user-8-rom-1.changes");
    secondWrapper.unmount();
  });
});

describe("JsDos save sync", () => {
  it("boots from the synced changes instead of browser storage", async () => {
    const changes = new Uint8Array([80, 75]);
    saveSyncMocks.prepare.mockResolvedValue([
      { slot: "autosave", bytes: changes },
    ]);
    const wrapper = await mountPlayer(makeHandle());

    expect(saveSyncMocks.args).toEqual([rom, 7, "jsdos"]);
    expect(saveSyncMocks.prepare).toHaveBeenCalledWith([]);
    const { fsChanges } = optionsOf();
    expect(fsChanges?.local).toBe(false);
    await expect(fsChanges?.pull?.("key")).resolves.toBe(changes);
    wrapper.unmount();
  });

  it("starts fresh when nothing was saved", async () => {
    const wrapper = await mountPlayer(makeHandle());

    await expect(optionsOf().fsChanges?.pull?.("key")).resolves.toBeNull();
    wrapper.unmount();
  });

  it("uploads each save js-dos makes, and serves it on the next pull", async () => {
    const wrapper = await mountPlayer(makeHandle());
    const bytes = new Uint8Array([1, 2]);

    await optionsOf().fsChanges?.push?.("key", bytes);

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([
      expect.objectContaining({
        slot: "autosave",
        fileName: "Windows Game.changes",
        bytes,
      }),
    ]);
    expect(saveSyncMocks.push).toHaveBeenCalled();
    await expect(optionsOf().fsChanges?.pull?.("key")).resolves.toBe(bytes);
    wrapper.unmount();
  });

  it("fails the save when the upload fails, so leaving asks first", async () => {
    saveSyncMocks.push.mockResolvedValue(false);
    const wrapper = await mountPlayer(makeHandle());

    await expect(
      optionsOf().fsChanges?.push?.("key", new Uint8Array([1])),
    ).rejects.toThrow();
    wrapper.unmount();
  });

  it("carries saves js-dos kept in the browser into the synced copy", async () => {
    const removeEntry = vi.fn().mockResolvedValue(undefined);
    const file = new File([new Uint8Array([9])], "changes", {
      lastModified: 1234,
    });
    const saves = {
      getFileHandle: vi
        .fn()
        .mockResolvedValue({ getFile: () => Promise.resolve(file) }),
      removeEntry,
    };
    vi.stubGlobal("navigator", {
      ...navigator,
      storage: {
        getDirectory: () =>
          Promise.resolve({
            getDirectoryHandle: () =>
              Promise.resolve({
                getDirectoryHandle: () => Promise.resolve(saves),
              }),
          }),
      },
    });
    const wrapper = await mountPlayer(makeHandle());

    expect(saves.getFileHandle).toHaveBeenCalledWith(
      "romm-user-7-rom-1.changes",
    );
    const [legacy] = saveSyncMocks.prepare.mock.calls[0]![0];
    expect(legacy).toMatchObject({ slot: "autosave", updatedAt: 1234 });
    expect([...legacy.bytes]).toEqual([9]);
    expect(removeEntry).toHaveBeenCalledWith("romm-user-7-rom-1.changes");
    wrapper.unmount();
    vi.unstubAllGlobals();
  });

  it("sends pending saves when the page goes away", async () => {
    const wrapper = await mountPlayer(makeHandle());

    window.dispatchEvent(new Event("pagehide"));

    expect(saveSyncMocks.pushOnUnload).toHaveBeenCalled();
    wrapper.unmount();
  });
});
