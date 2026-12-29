import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PlayerSaveFile } from "@/app/_rom/Player/saveSync";
import type { ParchmentStory } from "@/app/_rom/_parchment/parchmentStory";
import { saveSyncMocks } from "@/app/test-utils/deviceSaveSync";
import { detailedRomFixture, romFileFixture } from "@/app/utils/rom.fixtures";
import Parchment from "./Parchment.page.vue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  flushPlaySession: vi.fn(),
  getRom: vi.fn(),
  playSessionStart: vi.fn(),
  openParchment: vi.fn(),
  play: vi.fn(),
  readSaves: vi.fn(),
  readStory: vi.fn(),
  restoreSaves: vi.fn(),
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

vi.mock("@/app/plugins/router", () => ({
  ROUTES: { ROM: "rom", PLATFORM: "platform" },
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom: mocks.getRom },
}));

vi.mock("@/app/stores/auth", () => ({
  default: () => ({ user: { id: 7 } }),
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

vi.mock("@/app/components/shared/GameCover.vue", () => ({
  default: { template: "<div />" },
}));

vi.mock("@/app/composables/useBackgroundArt", () => ({
  useBackgroundArt: () => vi.fn(),
}));

vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
}));

vi.mock("@/app/composables/useFullscreenPref", async () => {
  const { ref } = await import("vue");
  return { useFullscreenPref: () => ({ fullscreenOnPlay: ref(false) }) };
});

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
  default: () => ({ getRomById: () => null }),
}));

vi.mock("@/app/composables/useThemeMode", () => ({
  useThemeMode: () => ({ isDark: { value: true } }),
}));

vi.mock("@/app/_rom/_parchment/parchmentPlayer", () => ({
  openParchment: mocks.openParchment,
  parchmentDocument: (id: string, dark: boolean) => `${id} dark=${dark}`,
  parchmentStorageId: (romId: number, userId: number) => `${romId}-${userId}`,
}));

vi.mock("@/app/_rom/_parchment/parchmentStory", () => ({
  findStoryFile: () => rom.files[0],
  readStory: mocks.readStory,
}));

vi.mock(
  "@/app/_rom/Player/saveSync",
  () => import("@/app/test-utils/deviceSaveSync"),
);

const rom = detailedRomFixture({
  id: 1,
  name: "Zork I",
  fs_name: "Zork I",
  fs_name_no_ext: "Zork I",
  files: [romFileFixture({ id: 5, file_name: "zork1.z3" })],
  platform_id: 2,
  platform_slug: "z-machine",
});
const story: ParchmentStory = {
  fileName: "story.z5",
  bytes: new Uint8Array([3]),
};
const held: PlayerSaveFile[] = [
  {
    slot: "cave.glksave",
    fileName: "cave.glksave",
    bytes: new Uint8Array([1]),
    updatedAt: 1000,
  },
];

beforeEach(() => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.resolve(new Response(new Uint8Array([3])))),
  );
  // happy-dom gives a detached frame no window.
  vi.spyOn(HTMLIFrameElement.prototype, "contentWindow", "get").mockReturnValue(
    window,
  );
  mocks.routeLeaveGuard = null;
  mocks.getRom.mockResolvedValue({ data: rom });
  mocks.readStory.mockReturnValue(story);
  mocks.readSaves.mockResolvedValue(held);
  mocks.restoreSaves.mockResolvedValue(undefined);
  mocks.play.mockResolvedValue(undefined);
  mocks.openParchment.mockResolvedValue({
    play: mocks.play,
    readSaves: mocks.readSaves,
    restoreSaves: mocks.restoreSaves,
  });
  saveSyncMocks.prepare.mockResolvedValue([]);
  saveSyncMocks.capture.mockResolvedValue(undefined);
  saveSyncMocks.push.mockResolvedValue(true);
  mocks.confirm.mockResolvedValue(false);
});

function mountView(): VueWrapper {
  return mount(Parchment, {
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
}

async function launch(): Promise<VueWrapper> {
  const wrapper = mountView();
  await flushPromises();
  await wrapper.get(".r-player__play").trigger("click");
  await flushPromises();
  return wrapper;
}

async function play(): Promise<VueWrapper> {
  const wrapper = await launch();
  await wrapper.get("iframe").trigger("load");
  await flushPromises();
  return wrapper;
}

describe("Parchment", () => {
  it("fetches the story file and opens it in the user's own storage", async () => {
    const wrapper = await launch();

    expect(fetch).toHaveBeenCalledWith(
      "/api/roms/1/content/zork1.z3?file_ids=5&purpose=play",
    );
    expect(mocks.readStory).toHaveBeenCalledWith(
      "zork1.z3",
      new Uint8Array([3]),
    );
    expect(wrapper.get("iframe").attributes("srcdoc")).toBe("1-7 dark=true");
    wrapper.unmount();
  });

  it("restores the synced saves before starting the story", async () => {
    const synced = [{ ...held[0]!, bytes: new Uint8Array([9]) }];
    saveSyncMocks.prepare.mockResolvedValue(synced);

    const wrapper = await play();

    expect(saveSyncMocks.args).toEqual([rom, 7, "parchment"]);
    expect(saveSyncMocks.prepare).toHaveBeenCalledWith(held);
    expect(mocks.restoreSaves).toHaveBeenCalledWith(synced);
    expect(mocks.play).toHaveBeenCalledWith(story);
    expect(mocks.restoreSaves.mock.invocationCallOrder[0]).toBeLessThan(
      mocks.play.mock.invocationCallOrder[0]!,
    );
    expect(mocks.playSessionStart).toHaveBeenCalledWith(rom);
    wrapper.unmount();
  });

  it("stays on the start page when the ROM has no story", async () => {
    mocks.readStory.mockReturnValue(null);

    const wrapper = await launch();

    expect(mocks.snackbarError).toHaveBeenCalledWith("play.parchment-no-story");
    expect(wrapper.find("iframe").exists()).toBe(false);
    wrapper.unmount();
  });

  it("reports a story the server does not send", async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(null, { status: 404 }));

    const wrapper = await launch();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.parchment-load-failed",
    );
    expect(wrapper.find("iframe").exists()).toBe(false);
    wrapper.unmount();
  });

  it("returns to the start page when Parchment cannot load", async () => {
    mocks.openParchment.mockRejectedValue(new Error("missing"));

    const wrapper = await play();

    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "play.parchment-load-failed",
    );
    expect(wrapper.find("iframe").exists()).toBe(false);
    expect(mocks.playSessionStart).not.toHaveBeenCalled();
    expect(
      wrapper.get(".r-player__play").attributes("disabled"),
    ).toBeUndefined();
    wrapper.unmount();
  });

  it("does not start a story the user quit while its saves synced", async () => {
    let finish: (saves: never[]) => void = () => undefined;
    saveSyncMocks.prepare.mockReturnValue(
      new Promise<never[]>((resolve) => {
        finish = resolve;
      }),
    );
    const wrapper = await play();
    await wrapper.get(".r-player__quit").trigger("click");
    finish([]);
    await flushPromises();

    expect(mocks.play).not.toHaveBeenCalled();
    expect(mocks.playSessionStart).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("captures and pushes the latest saves before leaving", async () => {
    const wrapper = await play();
    const latest = [{ ...held[0]!, bytes: new Uint8Array([5]) }];
    mocks.readSaves.mockResolvedValue(latest);

    expect(mocks.routeLeaveGuard?.({ fullPath: "/rom/1" })).toBe(false);
    await flushPromises();

    expect(saveSyncMocks.capture).toHaveBeenCalledWith(latest);
    expect(saveSyncMocks.push).toHaveBeenCalled();
    expect(mocks.routerReplace).toHaveBeenCalledWith("/rom/1");
    wrapper.unmount();
  });

  it("asks before leaving when a save did not reach the server", async () => {
    saveSyncMocks.push.mockResolvedValue(false);
    const wrapper = await play();

    mocks.routeLeaveGuard?.({ fullPath: "/rom/1" });
    await flushPromises();

    expect(mocks.confirm).toHaveBeenCalledWith(
      expect.objectContaining({ title: "play.quit-before-save-synced" }),
    );
    expect(mocks.routerReplace).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
