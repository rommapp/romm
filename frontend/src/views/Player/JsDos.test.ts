import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { saveSyncMocks } from "@/test-utils/deviceSaveSync";
import JsDos from "./JsDos.vue";
import {
  JSDOS_SANDBOX,
  type JsDosHost,
  type JsDosLaunch,
  type JsDosPlayer,
} from "./jsDosFrame";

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
  startJsDos: vi.fn(),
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

vi.mock("@/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform" },
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/stores/auth", () => ({
  default: () => ({ user: { id: mocks.userId } }),
}));

vi.mock("@/stores/playing", () => ({
  default: () => ({
    setPlaying: mocks.setPlaying,
    setStageActive: mocks.setStageActive,
  }),
}));

vi.mock("@/stores/roms", () => ({
  default: () => ({ getDetailedRom: () => null }),
}));

vi.mock("@/utils", () => ({
  getDownloadPath: ({ fileIDs }: { fileIDs: number[] }) =>
    `/api/roms/1/content/game.jsdos?file_ids=${fileIDs.join(",")}`,
  jsDosBundleFileIds: mocks.jsDosBundleFileIds,
}));

vi.mock("@/components/shared/GameCover.vue", () => ({
  default: { template: "<div />" },
}));

vi.mock("@/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
}));

vi.mock("@/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
}));

vi.mock("@/composables/usePageTitle", () => ({
  usePageTitle: vi.fn(),
}));

vi.mock("@/composables/usePlaySession", () => ({
  usePlaySession: () => ({
    start: mocks.playSessionStart,
    flush: mocks.flushPlaySession,
  }),
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.snackbarError }),
}));

vi.mock("@/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => mocks.galleryRom }),
}));

// The sync logic has its own suite.
vi.mock("@/utils/saveSync", () => import("@/test-utils/deviceSaveSync"));

// The runtime and what runs in the frame have suites of their own.
vi.mock("./jsDosRuntime", () => ({
  loadJsDosRuntime: mocks.loadRuntime,
}));

vi.mock("./jsDosFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./jsDosFrame")>()),
  startJsDos: mocks.startJsDos,
}));

const rom = {
  id: 1,
  name: "Windows Game",
  fs_name_no_ext: "Windows Game",
  platform_id: 2,
  platform_slug: "win9x",
  rom_user: { status: null },
};

const RUNTIME = { "js-dos.js": new Blob(["js-dos"]) };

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
  mocks.loadRuntime.mockResolvedValue(RUNTIME);
  mocks.startJsDos.mockReset();
  vi.spyOn(HTMLIFrameElement.prototype, "contentWindow", "get").mockReturnValue(
    window,
  );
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
});

function mountView(): VueWrapper {
  return mount(JsDos, {
    attachTo: document.body,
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

async function mountPlayer(handle: JsDosPlayer): Promise<VueWrapper> {
  mocks.startJsDos.mockReturnValue(handle);
  const wrapper = mountView();
  await flushPromises();
  await wrapper.get(".r-player__play").trigger("click");
  await frameLoaded();
  return wrapper;
}

async function frameLoaded() {
  await vi.waitFor(() => expect(mocks.startJsDos).toHaveBeenCalled());
  await flushPromises();
}

function launchOf(): JsDosLaunch {
  return mocks.startJsDos.mock.calls.at(-1)![1];
}

function hostOf(): JsDosHost {
  return mocks.startJsDos.mock.calls.at(-1)![2];
}

function makeHandle(saveResult = true) {
  return {
    save: vi.fn().mockResolvedValue(saveResult),
    stop: vi.fn(),
    fullscreenChanged: vi.fn(),
    close: vi.fn(),
  };
}

describe("JsDos runtime loading", () => {
  it("starts loading the runtime alongside the ROM payload", async () => {
    mountView();
    await flushPromises();

    expect(mocks.loadRuntime).toHaveBeenCalled();
  });

  it("runs js-dos in a frame with an origin of its own", async () => {
    const wrapper = await mountPlayer(makeHandle());

    const frame = wrapper.get("iframe");
    expect(frame.attributes("sandbox")).toBe(JSDOS_SANDBOX);
    expect(frame.attributes("allow")).toContain("cross-origin-isolated");
    expect(launchOf().runtime).toBe(RUNTIME);
    wrapper.unmount();
  });

  it("starts the game once, and gives up on a frame that shows another page", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);
    expect(handle.close).not.toHaveBeenCalled();

    await wrapper.get("iframe").trigger("load");

    expect(mocks.startJsDos).toHaveBeenCalledOnce();
    expect(handle.close).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("downloads only the bundle file of a folder ROM", async () => {
    mocks.jsDosBundleFileIds.mockReturnValue([42]);
    const wrapper = await mountPlayer(makeHandle());

    expect(mocks.jsDosBundleFileIds).toHaveBeenCalledWith(rom);
    expect(launchOf().bundleUrl).toContain("file_ids=42");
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

  it("returns to the launch view when js-dos could not start", async () => {
    const handle = makeHandle();
    const wrapper = await mountPlayer(handle);

    hostOf().failed("no factory");
    await flushPromises();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.stream-error-generic",
    );
    expect(handle.close).toHaveBeenCalled();
    expect(mocks.playSessionStart).not.toHaveBeenCalled();
    expect(wrapper.find("iframe").exists()).toBe(false);
    expect(wrapper.find(".r-player__play").exists()).toBe(true);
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

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(wrapper.find("iframe").exists()).toBe(false);
    expect(mocks.locationReload).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem("player:1:jsdos:launch")).toBe("true");
    wrapper.unmount();
  });

  it("boots straight away on the other side of the reload", async () => {
    sessionStorage.setItem("player:1:jsdos:launch", "true");
    mocks.startJsDos.mockReturnValue(makeHandle());
    const wrapper = mountView();
    await frameLoaded();

    expect(mocks.startJsDos).toHaveBeenCalledOnce();
    expect(mocks.playSessionStart).not.toHaveBeenCalled();
    hostOf().started();
    expect(mocks.playSessionStart).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("reports the context when no reload can produce one", async () => {
    setIsolated(false);
    setSecureContext(false);
    const wrapper = mountView();
    await flushPromises();

    await wrapper.get(".r-player__play").trigger("click");
    await flushPromises();

    expect(mocks.locationReload).not.toHaveBeenCalled();
    expect(mocks.snackbarError).toHaveBeenCalledWith("play.https-required");
    wrapper.unmount();
  });
});

describe("JsDos player exit", () => {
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

  it("scopes the save key to the RomM user", async () => {
    const wrapper = await mountPlayer(makeHandle());

    expect(launchOf().changesKey).toBe("romm-user-7-rom-1.changes");
    wrapper.unmount();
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
    expect(hostOf().pullChanges()).toBe(changes);
    wrapper.unmount();
  });

  it("starts fresh when nothing was saved", async () => {
    const wrapper = await mountPlayer(makeHandle());

    expect(hostOf().pullChanges()).toBeNull();
    wrapper.unmount();
  });

  it("uploads each save js-dos makes, and serves it on the next pull", async () => {
    const wrapper = await mountPlayer(makeHandle());
    const bytes = new Uint8Array([1, 2]);

    await hostOf().pushChanges(bytes);

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([
      expect.objectContaining({
        slot: "autosave",
        fileName: "Windows Game.changes",
        bytes,
      }),
    ]);
    expect(saveSyncMocks.push).toHaveBeenCalled();
    expect(hostOf().pullChanges()).toBe(bytes);
    wrapper.unmount();
  });

  it("fails the save when the upload fails, so leaving asks first", async () => {
    saveSyncMocks.push.mockResolvedValue(false);
    const wrapper = await mountPlayer(makeHandle());

    await expect(hostOf().pushChanges(new Uint8Array([1]))).rejects.toThrow();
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
