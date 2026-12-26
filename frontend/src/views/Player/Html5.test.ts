import {
  DOMWrapper,
  flushPromises,
  mount,
  type VueWrapper,
} from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { saveSyncMocks } from "@/test-utils/deviceSaveSync";
import { encodeHtml5Storage, html5FrameName } from "@/utils/html5Storage";
import { detailedRomFixture } from "@/utils/rom.fixtures";
import Html5 from "./Html5.vue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  flushPlaySession: vi.fn(),
  getRom: vi.fn(),
  launch: vi.fn(),
  playSessionStart: vi.fn(),
  routeLeaveGuard: null as ((to: { fullPath: string }) => unknown) | null,
  routerReplace: vi.fn(() => Promise.resolve()),
  setPlaying: vi.fn(),
  setStageActive: vi.fn(),
  snackbarError: vi.fn(),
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
  default: { getRom: mocks.getRom, launchHtml5Game: mocks.launch },
}));

vi.mock("@/stores/auth", () => ({
  default: () => ({ user: { id: 7 } }),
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

vi.mock("@/components/shared/GameCover.vue", () => ({
  default: { template: "<div />" },
}));

vi.mock("@/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
}));

vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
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

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.snackbarError }),
}));

vi.mock("@/stores/galleryRoms", () => ({
  default: () => ({ getRomById: () => null }),
}));

vi.mock("@/utils/saveSync", () => import("@/test-utils/deviceSaveSync"));

const GAME_URL = "/api/roms/1/html5/token/index.html";
const rom = detailedRomFixture({
  id: 1,
  name: "HexGL",
  fs_name: "HexGL",
  fs_name_no_ext: "HexGL",
  platform_id: 2,
  platform_slug: "browser",
  is_html5_game: true,
});
// Stands in for the frame's window, which a message must come from.
const gameWindow = { focus: vi.fn() } as unknown as Window;

// Stands in for the page that holds the game's frame, which happy-dom does not load.
let holder: Document;

function gameFrame() {
  return new DOMWrapper(holder.body).get("iframe");
}

beforeEach(() => {
  holder = document.implementation.createHTMLDocument();
  vi.spyOn(holder, "defaultView", "get").mockReturnValue(window);
  vi.spyOn(
    HTMLIFrameElement.prototype,
    "contentDocument",
    "get",
  ).mockReturnValue(holder);
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  vi.spyOn(HTMLIFrameElement.prototype, "contentWindow", "get").mockReturnValue(
    gameWindow,
  );
  mocks.routeLeaveGuard = null;
  mocks.getRom.mockResolvedValue({ data: rom });
  mocks.launch.mockResolvedValue({ data: { url: GAME_URL } });
  saveSyncMocks.prepare.mockResolvedValue([]);
  saveSyncMocks.capture.mockResolvedValue(undefined);
  saveSyncMocks.push.mockResolvedValue(true);
  mocks.confirm.mockResolvedValue(false);
});

async function launch(): Promise<VueWrapper> {
  const wrapper = mount(Html5, {
    global: {
      stubs: {
        RButton: {
          name: "RButton",
          props: { to: { type: [String, Object], default: undefined } },
          emits: ["click"],
          template: "<button @click=\"$emit('click')\"><slot /></button>",
        },
        RCard: { template: "<div><slot /></div>" },
        RSpinner: true,
        RSwitch: true,
      },
    },
  });
  await flushPromises();
  await wrapper.get(".r-player__play").trigger("click");
  await flushPromises();
  if (wrapper.find("iframe").exists()) {
    await wrapper.get("iframe").trigger("load");
  }
  return wrapper;
}

function store(key: string, value: string, source: Window = gameWindow) {
  const event = new MessageEvent("message", {
    data: { type: "romm:html5-storage", key, value },
  });
  Object.defineProperty(event, "source", { value: source });
  window.dispatchEvent(event);
}

async function leave() {
  mocks.routeLeaveGuard?.({ fullPath: "/rom/1" });
  await flushPromises();
}

describe("Html5", () => {
  it("opens the game in a frame without this origin's access", async () => {
    const wrapper = await launch();
    const frame = gameFrame();

    expect(mocks.launch).toHaveBeenCalledWith({ romId: 1 });
    expect(frame.attributes("src")).toBe(GAME_URL);
    expect(frame.attributes("sandbox")).toContain("allow-scripts");
    expect(frame.attributes("sandbox")).not.toContain("allow-same-origin");
    wrapper.unmount();
  });

  it("keeps the game from sending its frame to another site", async () => {
    const wrapper = await launch();

    expect(wrapper.get("iframe").attributes("srcdoc")).toContain(
      `http-equiv="Content-Security-Policy" content="frame-src 'self'"`,
    );
    wrapper.unmount();
  });

  it("starts the game on its synced saves", async () => {
    saveSyncMocks.prepare.mockResolvedValue([
      { slot: "autosave", bytes: encodeHtml5Storage({ level: "3" }) },
    ]);

    const wrapper = await launch();

    expect(saveSyncMocks.args).toEqual([rom, 7, "html5"]);
    expect(gameFrame().attributes("name")).toBe(html5FrameName({ level: "3" }));
    wrapper.unmount();
  });

  it("times the session once, from the first page", async () => {
    const wrapper = await launch();
    expect(mocks.playSessionStart).not.toHaveBeenCalled();

    await gameFrame().trigger("load");
    await gameFrame().trigger("load");

    expect(mocks.playSessionStart).toHaveBeenCalledExactlyOnceWith(rom);
    wrapper.unmount();
  });

  it("saves what the game stored before leaving", async () => {
    const wrapper = await launch();
    store("level", "4");

    await leave();

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([
      expect.objectContaining({
        slot: "autosave",
        fileName: "HexGL.storage.json",
        bytes: encodeHtml5Storage({ level: "4" }),
      }),
    ]);
    expect(mocks.routerReplace).toHaveBeenCalledWith("/rom/1");
    wrapper.unmount();
  });

  it("saves what the game stored while leaving", async () => {
    const wrapper = await launch();
    saveSyncMocks.push.mockImplementationOnce(() => {
      store("level", "5");
      return Promise.resolve(true);
    });

    await leave();

    expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([
      expect.objectContaining({ bytes: encodeHtml5Storage({ level: "5" }) }),
    ]);
    wrapper.unmount();
  });

  it("ignores messages from any other window", async () => {
    const wrapper = await launch();
    store("level", "99", window);

    await leave();

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([]);
    wrapper.unmount();
  });

  it("asks before leaving when a save did not reach the server", async () => {
    saveSyncMocks.push.mockResolvedValue(false);
    const wrapper = await launch();

    await leave();

    expect(mocks.confirm).toHaveBeenCalled();
    expect(mocks.routerReplace).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("stays on the start page when the launch fails", async () => {
    mocks.launch.mockRejectedValue(new Error("gone"));

    const wrapper = await launch();

    expect(mocks.snackbarError).toHaveBeenCalledWith("play.html5-load-failed");
    expect(wrapper.find("iframe").exists()).toBe(false);
    wrapper.unmount();
  });
});
