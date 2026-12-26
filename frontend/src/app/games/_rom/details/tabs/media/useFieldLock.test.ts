import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import { useFieldLock } from "./useFieldLock";

const { setRomLocks, refetchRom, error } = vi.hoisted(() => ({
  setRomLocks: vi.fn(),
  refetchRom: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/rom", () => ({ default: { setRomLocks } }));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ refetchRom }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error }),
}));

describe("useFieldLock", () => {
  beforeEach(() => {
    setRomLocks.mockReset().mockResolvedValue({ data: {} });
    refetchRom.mockReset().mockResolvedValue(undefined);
    error.mockReset();
  });

  it("locks an unlocked field and reloads the rom", async () => {
    const rom = ref(detailedRomFixture({ id: 7, locked_fields: [] }));
    const lock = useFieldLock(rom, "url_manual");

    expect(lock.isLocked()).toBe(false);
    await lock.toggle();

    expect(setRomLocks).toHaveBeenCalledWith({
      fields: ["url_manual"],
      locked: true,
      romIds: [7],
    });
    expect(refetchRom).toHaveBeenCalledWith(7);
    expect(lock.saving.value).toBe(false);
  });

  it("unlocks a locked field", async () => {
    const rom = ref(
      detailedRomFixture({ id: 7, locked_fields: ["url_screenshots"] }),
    );
    const lock = useFieldLock(rom, "url_screenshots");

    expect(lock.isLocked()).toBe(true);
    await lock.toggle();

    expect(setRomLocks).toHaveBeenCalledWith(
      expect.objectContaining({ locked: false }),
    );
  });

  it("reports a failed save", async () => {
    setRomLocks.mockRejectedValue(new Error("boom"));
    const lock = useFieldLock(
      ref(detailedRomFixture({ id: 7, locked_fields: [] })),
      "url_manual",
    );

    await lock.toggle();

    expect(error).toHaveBeenCalledOnce();
    expect(refetchRom).not.toHaveBeenCalled();
    expect(lock.saving.value).toBe(false);
  });
});
