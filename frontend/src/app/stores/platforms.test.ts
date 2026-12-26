import { describe, expect, it, vi } from "vitest";
import storePlatforms, { type Platform } from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";

const { getPlatforms } = vi.hoisted(() => ({ getPlatforms: vi.fn() }));

vi.mock("@/app/services/api/platform", () => ({ default: { getPlatforms } }));

function platform(id: number, displayName: string, romCount: number): Platform {
  return platformFixture({
    id,
    name: displayName,
    slug: displayName.toLowerCase().replaceAll(" ", "-"),
    rom_count: romCount,
  });
}

describe("platform store lists", () => {
  it("keeps empty platforms reachable from the Platforms index", () => {
    const store = storePlatforms();
    const empty = platform(1, "Game Boy", 0);
    const filled = platform(2, "Nintendo 64", 12);

    store.set([filled, empty]);

    expect(store.allPlatforms).toEqual([filled, empty]);
    expect(store.filledPlatforms).toEqual([filled]);
  });

  it("removes only the deleted platform when others share its slug", () => {
    const store = storePlatforms();
    const kept = platformFixture({ id: 1, slug: "genesis", rom_count: 40 });
    const deleted = platformFixture({ id: 2, slug: "genesis", rom_count: 0 });

    store.set([kept, deleted]);
    store.remove(deleted.id);

    expect(store.allPlatforms).toEqual([kept]);
  });
});

describe("platform store loading", () => {
  it("gives a second caller the list already on its way", async () => {
    const list = [platform(1, "Game Boy", 3)];
    getPlatforms.mockResolvedValue({ data: list });
    const store = storePlatforms();

    const first = store.fetchPlatforms();
    const second = store.fetchPlatforms();

    expect(await second).toEqual(list);
    expect(await first).toEqual(list);
    expect(getPlatforms).toHaveBeenCalledTimes(1);
  });

  it("asks again once the previous load has settled", async () => {
    getPlatforms.mockResolvedValue({ data: [] });
    const store = storePlatforms();

    await store.fetchPlatforms();
    await store.fetchPlatforms();

    expect(getPlatforms).toHaveBeenCalledTimes(2);
  });

  it("starts a new load after the running one when forced", async () => {
    const before = [platform(1, "Game Boy", 3)];
    const after = [platform(1, "Game Boy", 4)];
    getPlatforms
      .mockResolvedValueOnce({ data: before })
      .mockResolvedValueOnce({ data: after });
    const store = storePlatforms();

    const running = store.fetchPlatforms();
    const forced = store.fetchPlatforms({ force: true });

    expect(await running).toEqual(before);
    expect(await forced).toEqual(after);
    expect(getPlatforms).toHaveBeenCalledTimes(2);
    expect(store.allPlatforms).toEqual(after);
  });

  it("hands a second caller the failure of the load it joined", async () => {
    getPlatforms.mockRejectedValue(new Error("offline"));
    vi.spyOn(console, "error").mockImplementation(() => {});
    const store = storePlatforms();

    const first = store.fetchPlatforms();
    const second = store.fetchPlatforms();

    await expect(second).rejects.toThrow("offline");
    await expect(first).rejects.toThrow("offline");
    expect(store.fetchingPlatforms).toBe(false);
  });
});
