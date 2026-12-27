import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { saveSyncMocks } from "@/test-utils/deviceSaveSync";
import type { RuffleSourceAPI } from "@/types/ruffle";
import { zipRuffleSaves } from "@/utils/ruffleSaves";
import Ruffle from "./Ruffle.vue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  exitLeave: vi.fn(),
  routeLeaveGuard: null as ((to: { fullPath: string }) => unknown) | null,
  getRom: vi.fn(),
  openRuffle: vi.fn(),
  playSessionStart: vi.fn(),
  flushPlaySession: vi.fn(),
  snackbarError: vi.fn(),
  push: vi.fn(),
  setPlaying: vi.fn(),
  setStageActive: vi.fn(),
}));

vi.mock("vue-i18n");

vi.mock("vue-router", () => ({
  onBeforeRouteLeave: (guard: (to: { fullPath: string }) => unknown) => {
    mocks.routeLeaveGuard = guard;
  },
  useRoute: () => ({ params: { rom: "1" } }),
  useRouter: () => ({ push: mocks.push }),
}));

vi.mock("@/stores/auth", () => ({ default: () => ({ user: { id: 7 } }) }));

vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.snackbarError }),
}));

vi.mock("@/composables/usePlayerExit", () => ({
  usePlayerExit: () => ({
    leave: mocks.exitLeave,
    guard: () => Promise.resolve(true),
  }),
}));

vi.mock("@/utils/saveSync", () => import("@/test-utils/deviceSaveSync"));

vi.mock("@/utils/ruffleFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/utils/ruffleFrame")>()),
  openRuffle: mocks.openRuffle,
}));

vi.mock("@/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform" },
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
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
  getDownloadPath: () => "/api/roms/1/content/game.swf",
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

vi.mock("@/composables/usePageTitle", () => ({
  usePageTitle: vi.fn(),
}));

vi.mock("@/composables/usePlaySession", () => ({
  usePlaySession: () => ({
    start: mocks.playSessionStart,
    flush: mocks.flushPlaySession,
  }),
}));

vi.mock("@/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => null }),
}));

const rom = {
  id: 1,
  name: "Flash Game",
  fs_name_no_ext: "Flash Game",
  platform_id: 2,
  platform_slug: "flash",
  rom_user: { status: null },
};

let frameDocument: Document;

beforeEach(() => {
  // happy-dom gives a srcdoc frame no document of its own.
  frameDocument = document.implementation.createHTMLDocument();
  const frame = HTMLIFrameElement.prototype;
  vi.spyOn(frame, "contentDocument", "get").mockReturnValue(frameDocument);
  vi.spyOn(frame, "contentWindow", "get").mockReturnValue(window);
  localStorage.clear();
  saveSyncMocks.prepare.mockResolvedValue([]);
  saveSyncMocks.capture.mockResolvedValue(undefined);
  saveSyncMocks.push.mockResolvedValue(true);
  mocks.confirm.mockResolvedValue(false);
  mocks.getRom.mockResolvedValue({ data: rom });
  mocks.openRuffle.mockResolvedValue(null);
});

function makeRuffleSource(): RuffleSourceAPI {
  const player: HTMLElement = Object.assign(document.createElement("div"), {
    load: vi.fn(async () => {
      await nextTick();
      player.dispatchEvent(new Event("loadeddata"));
    }),
    fullscreenEnabled: false,
    enterFullscreen: vi.fn(),
  });
  return {
    createPlayer: () => player,
  } as unknown as RuffleSourceAPI;
}

async function mountAndPlay(): Promise<VueWrapper> {
  const wrapper = mount(Ruffle, {
    attachTo: document.body,
    global: {
      stubs: {
        RButton: {
          emits: ["click"],
          template: "<button @click=\"$emit('click')\"><slot /></button>",
        },
        RCard: { template: "<div><slot /></div>" },
        RIcon: true,
        RSpinner: true,
        RSwitch: true,
      },
    },
  });
  await flushPromises();
  await wrapper.get(".r-player__play").trigger("click");
  await flushPromises();
  await nextTick();
  await wrapper.get("iframe").trigger("load");
  await flushPromises();
  return wrapper;
}

function dispatchUnload(): Event {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event;
}

describe("Ruffle launch", () => {
  it("guards the unload once a player is running", async () => {
    mocks.openRuffle.mockResolvedValue(makeRuffleSource());

    const wrapper = await mountAndPlay();

    expect(mocks.playSessionStart).toHaveBeenCalledOnce();
    expect(dispatchUnload().defaultPrevented).toBe(true);
    wrapper.unmount();
  });

  it("runs the game in a frame that cannot navigate the app", async () => {
    const source = makeRuffleSource();
    mocks.openRuffle.mockResolvedValue(source);

    const wrapper = await mountAndPlay();
    const frame = wrapper.get("iframe");

    expect(frame.attributes("srcdoc")).toContain("Content-Security-Policy");
    expect(frame.attributes("sandbox")).toContain("allow-scripts");
    expect(frame.attributes("sandbox")).not.toContain("allow-top-navigation");
    expect(frameDocument.body.children).toHaveLength(1);
    expect(source.createPlayer().load).toHaveBeenCalledWith(
      expect.objectContaining({ allowScriptAccess: false }),
    );
    wrapper.unmount();
  });

  it("gives a loaded game the keyboard, also after a cancelled quit", async () => {
    const source = makeRuffleSource();
    const focus = vi.spyOn(source.createPlayer(), "focus");
    mocks.openRuffle.mockResolvedValue(source);
    const wrapper = await mountAndPlay();
    expect(focus).toHaveBeenCalledOnce();

    localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(1)));
    saveSyncMocks.push.mockResolvedValue(false);
    await wrapper.get(".r-player__quit").trigger("click");
    await flushPromises();

    expect(source.createPlayer().load).toHaveBeenCalledTimes(2);
    expect(focus).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  // A failed launch used to leave the running state set, so the browser asked
  // for a leave confirmation with no game behind it.
  it("clears the running state when no Ruffle source is available", async () => {
    const wrapper = await mountAndPlay();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.parchment-load-failed",
    );
    expect(mocks.playSessionStart).not.toHaveBeenCalled();
    expect(mocks.setPlaying).toHaveBeenLastCalledWith(false);
    expect(dispatchUnload().defaultPrevented).toBe(false);
    wrapper.unmount();
  });
});

const HOST = window.location.hostname;
const SWF_KEY = "api/roms/1/content/game.swf/progress";

function sol(marker: number): Uint8Array {
  return new Uint8Array([
    0x00,
    0xbf,
    0,
    0,
    0,
    9,
    0x54,
    0x43,
    0x53,
    0x4f,
    marker,
  ]);
}

function stored(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes));
}

describe("Ruffle saves", () => {
  beforeEach(() => {
    mocks.openRuffle.mockResolvedValue(makeRuffleSource());
  });

  it("syncs saves left in storage and restores the synced copy", async () => {
    localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(1)));
    saveSyncMocks.prepare.mockResolvedValue([
      { slot: "autosave", bytes: zipRuffleSaves({ [SWF_KEY]: sol(2) }) },
    ]);

    const wrapper = await mountAndPlay();

    const [leftover] = saveSyncMocks.prepare.mock.calls[0]![0];
    expect(leftover).toMatchObject({
      slot: "autosave",
      fileName: "Flash Game.sol.zip",
    });
    expect(localStorage.getItem(`${HOST}/${SWF_KEY}`)).toBe(stored(sol(2)));
    wrapper.unmount();
  });

  it("uploads the saves and clears them from storage on quit", async () => {
    const wrapper = await mountAndPlay();
    localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(3)));

    expect(mocks.routeLeaveGuard?.({ fullPath: "/rom/1" })).toBe(false);
    await flushPromises();

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([
      expect.objectContaining({ slot: "autosave" }),
    ]);
    expect(saveSyncMocks.push).toHaveBeenCalled();
    expect(localStorage.getItem(`${HOST}/${SWF_KEY}`)).toBeNull();
    expect(mocks.exitLeave).toHaveBeenCalledWith("/rom/1");
    expect(frameDocument.body.children).toHaveLength(0);
    wrapper.unmount();
  });

  it("sends the saves and keeps them in storage as the page goes away", async () => {
    const wrapper = await mountAndPlay();
    localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(4)));

    window.dispatchEvent(new Event("pagehide"));

    expect(saveSyncMocks.captureOnUnload).toHaveBeenCalledWith([
      expect.objectContaining({ slot: "autosave" }),
    ]);
    expect(localStorage.getItem(`${HOST}/${SWF_KEY}`)).toBe(stored(sol(4)));
    wrapper.unmount();
  });

  it("uploads a change once two polls agree on it", async () => {
    // Only the poll is faked; mounting still flushes on real timers.
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const wrapper = await mountAndPlay();
    try {
      await vi.advanceTimersByTimeAsync(1000);
      expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([]);

      localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(5)));
      await vi.advanceTimersByTimeAsync(1000);
      expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([]);

      await vi.advanceTimersByTimeAsync(1000);
      expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([
        expect.objectContaining({ slot: "autosave" }),
      ]);

      await vi.advanceTimersByTimeAsync(1000);
      expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([]);
    } finally {
      vi.useRealTimers();
      wrapper.unmount();
    }
  });

  it("restarts the game when the player stays after a failed upload", async () => {
    saveSyncMocks.push.mockResolvedValue(false);
    const wrapper = await mountAndPlay();
    localStorage.setItem(`${HOST}/${SWF_KEY}`, stored(sol(3)));

    mocks.routeLeaveGuard?.({ fullPath: "/rom/1" });
    await flushPromises();

    expect(mocks.confirm).toHaveBeenCalledWith(
      expect.objectContaining({ title: "play.quit-before-save-synced" }),
    );
    expect(mocks.exitLeave).not.toHaveBeenCalled();
    expect(localStorage.getItem(`${HOST}/${SWF_KEY}`)).toBe(stored(sol(3)));
    expect(frameDocument.body.children).toHaveLength(1);
    wrapper.unmount();
  });
});
