import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { saveSyncMocks } from "@/test-utils/deviceSaveSync";
import { encodeHtml5Storage } from "@/utils/html5Storage";
import { detailedRomFixture } from "@/utils/rom.fixtures";
import Html5 from "./Html5.vue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  flushPlaySession: vi.fn(),
  getRom: vi.fn(),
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
  default: { getRom: mocks.getRom },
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

const rom = detailedRomFixture({
  id: 1,
  name: "HexGL",
  fs_name: "HexGL",
  fs_name_no_ext: "HexGL",
  platform_id: 2,
  platform_slug: "browser",
  is_html5_game: true,
});
let contentType: string;

beforeEach(() => {
  localStorage.clear();
  contentType = "text/html";
  vi.spyOn(
    HTMLIFrameElement.prototype,
    "contentDocument",
    "get",
  ).mockImplementation(() => ({ contentType }) as Document);
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  mocks.routeLeaveGuard = null;
  mocks.getRom.mockResolvedValue({ data: rom });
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

async function leave() {
  mocks.routeLeaveGuard?.({ fullPath: "/rom/1" });
  await flushPromises();
}

describe("Html5", () => {
  it("opens the game's own address", async () => {
    const wrapper = await launch();

    expect(wrapper.get("iframe").attributes("src")).toBe("/api/roms/1/html5/");
    wrapper.unmount();
  });

  it("starts the game on its synced saves and clears them after", async () => {
    saveSyncMocks.prepare.mockResolvedValue([
      { slot: "autosave", bytes: encodeHtml5Storage({ level: "3" }) },
    ]);

    const wrapper = await launch();

    expect(saveSyncMocks.args).toEqual([rom, 7, "html5"]);
    expect(localStorage.getItem("level")).toBe("3");

    wrapper.unmount();
    expect(localStorage.getItem("level")).toBeNull();
  });

  it("times the session once, from the first page", async () => {
    const wrapper = await launch();
    await wrapper.get("iframe").trigger("load");

    expect(mocks.playSessionStart).toHaveBeenCalledExactlyOnceWith(rom);
    wrapper.unmount();
  });

  it("saves what the game stored before and while leaving", async () => {
    const wrapper = await launch();
    localStorage.setItem("level", "4");
    saveSyncMocks.push.mockImplementationOnce(() => {
      localStorage.setItem("level", "5");
      return Promise.resolve(true);
    });

    await leave();

    expect(saveSyncMocks.capture).toHaveBeenCalledWith([
      expect.objectContaining({
        slot: "autosave",
        fileName: "HexGL.storage.json",
        bytes: encodeHtml5Storage({ level: "4" }),
      }),
    ]);
    expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([
      expect.objectContaining({ bytes: encodeHtml5Storage({ level: "5" }) }),
    ]);
    expect(mocks.routerReplace).toHaveBeenCalledWith("/rom/1");
    wrapper.unmount();
  });

  it("saves nothing for a game that stored nothing", async () => {
    const wrapper = await launch();

    await leave();

    expect(saveSyncMocks.capture).toHaveBeenLastCalledWith([]);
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
    contentType = "application/json";

    const wrapper = await launch();

    expect(mocks.snackbarError).toHaveBeenCalledWith("play.html5-load-failed");
    expect(wrapper.find("iframe").exists()).toBe(false);
    wrapper.unmount();
  });
});
