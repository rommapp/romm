import { expect, it, vi } from "vitest";
import { detailedRomFixture } from "@/utils/rom.fixtures";
import { BatterySave } from "./saves";

const push = vi.hoisted(() => vi.fn(() => Promise.resolve()));

vi.mock("@/islands/snapshots/session", () => ({
  sessionTarget: () => ({}),
  sendPushOnUnload: vi.fn(),
  SnapshotSession: class {
    push = push;
    hold = vi.fn();
  },
}));
vi.mock("@/services/api/save", () => ({
  saveApi: {},
  sessionSaveFile: () => ({ name: "game.srm" }),
  sessionScreenshotFile: () => ({ name: "game.png" }),
}));
vi.mock("@/services/pending-asset", () => ({
  default: {
    write: () => Promise.resolve(true),
    clear: () => Promise.resolve(),
  },
  claimPendingAsset: () => () => undefined,
  pendingAssetId: () => "7",
}));

it("settles only once a write still waiting for its screenshot is stored", async () => {
  const rom = detailedRomFixture({ id: 7, name: "Game" });
  const battery = new BatterySave(rom, "gambatte", {
    save: null,
    snapshot: null,
    slot: "Slot 1",
  });
  const image = new ArrayBuffer(1);
  const screenshot = new Promise<ArrayBuffer>((resolve) =>
    setTimeout(() => resolve(image), 10),
  );
  void battery.write(new Uint8Array([1]), screenshot);
  await battery.settled();
  expect(push).toHaveBeenCalledWith(
    expect.objectContaining({
      save: expect.objectContaining({ screenshot: image }),
    }),
  );
});
