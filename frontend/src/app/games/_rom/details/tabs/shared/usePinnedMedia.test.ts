import { flushPromises } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { reactive, shallowRef } from "vue";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import { detailedRomFixture, romUserFixture } from "@/app/utils/rom.fixtures";
import { usePinnedMedia } from "./usePinnedMedia";

vi.mock("vue-i18n");

vi.mock("@/app/services/api/rom", () => ({
  default: { updateUserRomProps: vi.fn() },
}));

const auth = vi.hoisted(() => ({ scopes: ["roms.user.write"] }));
vi.mock("@/app/stores/auth", () => ({ default: () => auth }));

const snackbarError = vi.fn();
const syncCachedRom = vi.fn();
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ syncCachedRom }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError }),
}));

vi.mock("@/app/game-media/pinnedMedia", () => ({
  PINNED_MEDIA_MAX_ITEMS: 3,
  pinnedMediaKeys: (rom: DetailedRom) =>
    rom.rom_user.pinned_media ?? ["file:1"],
  togglePinnedMediaKey: (keys: string[], key: string) =>
    keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key],
}));

const update = vi.mocked(romApi.updateUserRomProps);

let nextRomId = 1;

function romWithPins(pinnedMedia: string[] | null): DetailedRom {
  return reactive(
    detailedRomFixture({
      id: nextRomId++,
      rom_user: romUserFixture({ pinned_media: pinnedMedia }),
    }),
  );
}

beforeEach(() => {
  update.mockReset();
  snackbarError.mockReset();
});

describe("usePinnedMedia", () => {
  it("materializes the default selection on the first toggle", async () => {
    update.mockResolvedValue({} as never);
    const rom = romWithPins(null);
    const { isPinned, isCustomized, togglePin } = usePinnedMedia(rom);

    expect(isPinned.value?.("file:1")).toBe(true);
    expect(isCustomized.value).toBe(false);

    togglePin("file:2");
    expect(rom.rom_user.pinned_media).toEqual(["file:1", "file:2"]);
    expect(isCustomized.value).toBe(true);
    await flushPromises();
    expect(update).toHaveBeenCalledWith({
      romId: rom.id,
      data: { pinned_media: ["file:1", "file:2"] },
    });
  });

  it("sends toggles from every caller one after another, in click order", async () => {
    const releases: (() => void)[] = [];
    update.mockImplementation(
      () => new Promise((resolve) => releases.push(() => resolve({} as never))),
    );
    const rom = romWithPins([]);
    const screenshots = usePinnedMedia(rom);
    const artwork = usePinnedMedia(rom);

    screenshots.togglePin("file:1");
    artwork.togglePin("file:2");
    await flushPromises();
    expect(update).toHaveBeenCalledTimes(1);

    releases[0]!();
    await flushPromises();
    expect(update).toHaveBeenCalledTimes(2);
    expect(update.mock.calls[1]![0].data).toEqual({
      pinned_media: ["file:1", "file:2"],
    });
    releases[1]!();
    await flushPromises();
  });

  it("restores the previous pins and reports a failed write", async () => {
    update.mockRejectedValue(new Error("offline"));
    const rom = romWithPins(["file:1"]);
    const { togglePin } = usePinnedMedia(rom);

    togglePin("file:1");
    expect(rom.rom_user.pinned_media).toEqual([]);
    await flushPromises();
    expect(rom.rom_user.pinned_media).toEqual(["file:1"]);
    expect(snackbarError).toHaveBeenCalledWith(
      "rom.pinned-media-update-failed",
      expect.anything(),
    );
  });

  it("keeps a newer pin when an earlier write fails", async () => {
    update
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({} as never);
    const rom = romWithPins([]);
    const { togglePin } = usePinnedMedia(rom);

    togglePin("file:1");
    togglePin("file:2");
    await flushPromises();
    expect(rom.rom_user.pinned_media).toEqual(["file:1", "file:2"]);
    expect(snackbarError).toHaveBeenCalledOnce();
  });

  it("restores the last saved pins when every pending write fails", async () => {
    update.mockRejectedValue(new Error("offline"));
    const rom = romWithPins(["file:9"]);
    const { togglePin } = usePinnedMedia(rom);

    togglePin("file:1");
    togglePin("file:2");
    await flushPromises();
    expect(rom.rom_user.pinned_media).toEqual(["file:9"]);
  });

  it("settles on the ROM a refetch swapped in mid-write", async () => {
    update.mockResolvedValue({} as never);
    const loaded = romWithPins([]);
    const current = shallowRef(loaded);
    const { togglePin } = usePinnedMedia(() => current.value);

    togglePin("file:1");
    const refetched = reactive(
      detailedRomFixture({
        id: loaded.id,
        rom_user: romUserFixture({ pinned_media: [] }),
      }),
    );
    current.value = refetched;
    await flushPromises();
    expect(refetched.rom_user.pinned_media).toEqual(["file:1"]);
  });

  it("refuses a pin past the limit without writing", async () => {
    const rom = romWithPins(["file:1", "file:2", "file:3"]);
    const { togglePin } = usePinnedMedia(rom);

    togglePin("file:4");
    await flushPromises();
    expect(rom.rom_user.pinned_media).toEqual(["file:1", "file:2", "file:3"]);
    expect(update).not.toHaveBeenCalled();
    expect(snackbarError).toHaveBeenCalledWith(
      'rom.pinned-media-limit:{"n":3}',
      expect.anything(),
    );
  });

  it("hides pin controls without the roms.user.write scope", () => {
    auth.scopes = [];
    const { isPinned } = usePinnedMedia(romWithPins(["file:1"]));

    expect(isPinned.value).toBeUndefined();
    auth.scopes = ["roms.user.write"];
  });

  it("resets to the default selection", async () => {
    update.mockResolvedValue({} as never);
    const rom = romWithPins(["file:9"]);
    const { resetPins } = usePinnedMedia(rom);

    resetPins();
    expect(rom.rom_user.pinned_media).toBeNull();
    await flushPromises();
    expect(update).toHaveBeenCalledWith({
      romId: rom.id,
      data: { pinned_media: null },
    });
  });
});
