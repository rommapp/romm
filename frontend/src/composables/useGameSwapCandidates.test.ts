import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, ref, type Ref } from "vue";
import {
  SWAP_REFRESH_MS,
  useGameSwapCandidates,
} from "./useGameSwapCandidates";
import { swapCandidateFixture } from "@/utils/swapCandidate.fixtures";

const mocks = vi.hoisted(() => ({
  swapCandidates: vi.fn(),
  handlers: {} as Record<string, (payload: unknown) => void>,
}));

vi.mock("@/services/api/streaming", () => ({
  default: { swapCandidates: mocks.swapCandidates },
}));
vi.mock("@/composables/useSocketEvent", () => ({
  useSocketEvent: (event: string, handler: (payload: unknown) => void) => {
    mocks.handlers[event] = handler;
  },
}));

const candidate = swapCandidateFixture;

function refusal(status: number) {
  return Object.assign(new Error("x"), {
    isAxiosError: true,
    response: { status },
  });
}

function setup(open: Ref<boolean>) {
  let api!: ReturnType<typeof useGameSwapCandidates>;
  mount(
    defineComponent({
      setup() {
        api = useGameSwapCandidates(open, () => ({
          platform: "snes",
          container: "c1",
          claimedAt: "t1",
        }));
        return () => null;
      },
    }),
  );
  return api;
}

describe("useGameSwapCandidates", () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem("romm:v2:stream:swap-collection", "7");
    mocks.swapCandidates.mockReset();
    mocks.swapCandidates.mockResolvedValue({
      data: { collection_id: 7, collection_name: "Night", candidates: [] },
    });
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it("fetches when the picker opens, not while it is closed", async () => {
    const open = ref(false);
    setup(open);
    await flushPromises();
    expect(mocks.swapCandidates).not.toHaveBeenCalled();
    open.value = true;
    await flushPromises();
    expect(mocks.swapCandidates).toHaveBeenCalledTimes(1);
    expect(mocks.swapCandidates).toHaveBeenCalledWith("snes", 7, "c1", "t1");
  });

  it("re-fetches on collection:updated for its own collection only", async () => {
    setup(ref(true));
    await flushPromises();
    mocks.swapCandidates.mockClear();
    mocks.handlers["collection:updated"]!({ collection_id: 99 });
    await flushPromises();
    expect(mocks.swapCandidates).not.toHaveBeenCalled();
    mocks.handlers["collection:updated"]!({ collection_id: 7 });
    await flushPromises();
    expect(mocks.swapCandidates).toHaveBeenCalledTimes(1);
  });

  it("re-fetches when the tab regains focus", async () => {
    setup(ref(true));
    await flushPromises();
    mocks.swapCandidates.mockClear();
    window.dispatchEvent(new Event("focus"));
    await flushPromises();
    expect(mocks.swapCandidates).toHaveBeenCalledTimes(1);
  });

  it("re-fetches every 30 s while open and stops when closed", async () => {
    const open = ref(true);
    setup(open);
    await flushPromises();
    mocks.swapCandidates.mockClear();
    await vi.advanceTimersByTimeAsync(SWAP_REFRESH_MS);
    expect(mocks.swapCandidates).toHaveBeenCalledTimes(1);
    open.value = false;
    await flushPromises();
    await vi.advanceTimersByTimeAsync(SWAP_REFRESH_MS * 2);
    expect(mocks.swapCandidates).toHaveBeenCalledTimes(1);
  });

  it("shows a game added after the first read", async () => {
    mocks.swapCandidates.mockResolvedValueOnce({
      data: { candidates: [candidate(1)] },
    });
    const api = setup(ref(true));
    await flushPromises();
    expect(api.candidates.value).toHaveLength(1);
    mocks.swapCandidates.mockResolvedValueOnce({
      data: { candidates: [candidate(1), candidate(2)] },
    });
    mocks.handlers["collection:updated"]!({ collection_id: 7 });
    await flushPromises();
    expect(api.candidates.value.map((c) => c.rom_id)).toEqual([1, 2]);
  });

  it("remembers only the collection id, never the list", async () => {
    mocks.swapCandidates.mockResolvedValue({
      data: { candidates: [candidate(1)] },
    });
    setup(ref(true));
    await flushPromises();
    const stored = Object.values(localStorage).join("|");
    expect(stored).not.toContain("Game 1");
  });

  it("stops retrying and flags the station when it answers 400", async () => {
    mocks.swapCandidates.mockRejectedValue(refusal(400));
    const api = setup(ref(true));
    await flushPromises();
    expect(api.unsupported.value).toBe(true);
    expect(api.failed.value).toBe(false);
    mocks.swapCandidates.mockClear();
    vi.advanceTimersByTime(SWAP_REFRESH_MS * 2);
    await flushPromises();
    expect(mocks.swapCandidates).not.toHaveBeenCalled();
  });

  it("drops the old collection's rows when another is chosen", async () => {
    mocks.swapCandidates.mockResolvedValueOnce({
      data: {
        collection_id: 7,
        collection_name: "A",
        candidates: [candidate(1)],
      },
    });
    const api = setup(ref(true));
    await flushPromises();
    expect(api.candidates.value).toHaveLength(1);
    mocks.swapCandidates.mockReturnValue(new Promise(() => {}));
    api.collectionId.value = 8;
    await flushPromises();
    expect(api.candidates.value).toHaveLength(0);
  });

  it.each([403, 404])(
    "keeps the collection and stops retrying on %i, focus included",
    async (status) => {
      mocks.swapCandidates.mockRejectedValue(refusal(status));
      const api = setup(ref(true));
      await flushPromises();
      // A refusal can be about the claim; the picker forgets a collection
      // only once its list no longer offers it.
      expect(api.collectionId.value).toBe(7);
      expect(api.refused.value).toBe(true);
      expect(api.failed.value).toBe(false);
      mocks.swapCandidates.mockClear();
      vi.advanceTimersByTime(SWAP_REFRESH_MS * 2);
      window.dispatchEvent(new Event("focus"));
      await flushPromises();
      expect(mocks.swapCandidates).not.toHaveBeenCalled();
    },
  );

  it("does not re-fetch on focus once the station answered 400", async () => {
    mocks.swapCandidates.mockRejectedValue(refusal(400));
    const api = setup(ref(true));
    await flushPromises();
    expect(api.unsupported.value).toBe(true);
    mocks.swapCandidates.mockClear();
    window.dispatchEvent(new Event("focus"));
    await flushPromises();
    expect(mocks.swapCandidates).not.toHaveBeenCalled();
  });

  it("asks again once the host picks another collection after a refusal", async () => {
    mocks.swapCandidates.mockRejectedValueOnce(refusal(403));
    const api = setup(ref(true));
    await flushPromises();
    expect(api.refused.value).toBe(true);
    api.collectionId.value = 8;
    await flushPromises();
    expect(mocks.swapCandidates).toHaveBeenLastCalledWith(
      "snes",
      8,
      "c1",
      "t1",
    );
    expect(api.refused.value).toBe(false);
  });
});
