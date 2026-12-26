import { flushPromises } from "@vue/test-utils";
import axios from "axios";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import storeGalleryFilter from "@/stores/galleryFilter";
// Import after the mock so the store binds to the mocked rom API.
import storeGalleryRoms, {
  orderSupportsLetters,
  SELECT_ALL_PAGE_SIZE,
  type GalleryOrderKey,
} from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";
import { platformFixture } from "@/utils/platform.fixtures";
import { romFixture } from "@/utils/rom.fixtures";

const { getRoms, getFilterValues } = vi.hoisted(() => ({
  getRoms: vi.fn(),
  getFilterValues: vi.fn(),
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRoms, getFilterValues },
}));

interface Deferred {
  promise: Promise<unknown>;
  resolve: (value: unknown) => void;
}

function deferred(): Deferred {
  let resolve!: (value: unknown) => void;
  const promise = new Promise<unknown>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function windowResponse(total: number | null = 1000, items: unknown[] = []) {
  return { data: { total, items, char_index: {}, rom_id_index: [] } };
}

describe("galleryRoms windowed fetch", () => {
  beforeEach(() => {
    getRoms.mockReset();
    getFilterValues.mockReset();
    // Resolve the batched-apply frame yield synchronously so a window's
    // `finally` (which drains the queue) runs without waiting a real frame.
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });

  // The backend ranks a search by relevance only when no sort key is sent.
  it("sends an empty sort key when no sort is set", () => {
    getRoms.mockImplementation(() => Promise.resolve(windowResponse()));
    const store = storeGalleryRoms();
    store.setOrderBy(null);

    store.syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].orderBy).toBe("");
  });

  it("collapses many visible positions into one request per 72-item window", async () => {
    getRoms.mockImplementation(() => Promise.resolve(windowResponse()));
    const store = storeGalleryRoms();

    // Every position falls inside the first 72-item window.
    store.syncVisibleWindows([0, 5, 40, 71]);

    expect(getRoms).toHaveBeenCalledTimes(1);
    expect(getRoms.mock.calls[0]![0].offset).toBe(0);

    // Positions straddling the window boundary hit exactly two windows.
    await flushPromises();
    getRoms.mockClear();
    store.byPosition = new Map();
    store.loadedWindows = new Set();
    store.syncVisibleWindows([70, 72, 100]);
    const offsets = getRoms.mock.calls
      .map((c) => c[0].offset)
      .sort((a, b) => a - b);
    expect(offsets).toEqual([0, 72]);

    await flushPromises();
  });

  it("caps concurrent window fetches and drains the queue as slots free up", async () => {
    const pending = new Map<number, Deferred>();
    getRoms.mockImplementation((params: { offset: number }) => {
      const d = deferred();
      pending.set(params.offset, d);
      return d.promise;
    });
    const store = storeGalleryRoms();

    // Six distinct windows want to load at once (0, 72, ..., 360).
    store.syncVisibleWindows([0, 72, 144, 216, 288, 360]);

    // Only MAX_CONCURRENT_WINDOWS (4) may be in flight; the rest are parked.
    expect(getRoms).toHaveBeenCalledTimes(4);

    // Resolve the four in-flight windows; each freed slot pulls one from the
    // queue until all six have run.
    for (const offset of [0, 72, 144, 216]) {
      pending.get(offset)?.resolve(windowResponse());
    }
    await flushPromises();

    expect(getRoms).toHaveBeenCalledTimes(6);
    const offsets = getRoms.mock.calls
      .map((c) => c[0].offset)
      .sort((a, b) => a - b);
    expect(offsets).toEqual([0, 72, 144, 216, 288, 360]);
  });

  it("does not exceed the cap even as queued windows drain", async () => {
    let inFlight = 0;
    let peak = 0;
    const pending: Deferred[] = [];
    getRoms.mockImplementation(() => {
      inFlight++;
      peak = Math.max(peak, inFlight);
      const d = deferred();
      pending.push(d);
      return d.promise.finally(() => {
        inFlight--;
      });
    });
    const store = storeGalleryRoms();

    store.syncVisibleWindows([0, 72, 144, 216, 288, 360, 432, 504]);

    // Drain by resolving windows one at a time; the peak in-flight count must
    // never pass the cap of 4.
    while (pending.length > 0) {
      pending.shift()?.resolve(windowResponse());
      await flushPromises();
    }

    expect(peak).toBe(4);
    expect(getRoms).toHaveBeenCalledTimes(8);
  });

  // Surfaces that render none of the sidecars (the Settings "Missing" tab)
  // opt out of them, so the backend skips three whole-library scans per
  // request instead of computing two the caller throws away (issue #3992).
  it("lets the bootstrap opt out of the sidecars its caller does not render", async () => {
    getRoms.mockResolvedValue({
      data: { total: 12, items: [], char_index: {}, rom_id_index: [] },
    });
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata({
      withCharIndex: false,
      withRomIdIndex: false,
    });

    const params = getRoms.mock.calls[0]![0];
    expect(params.withCharIndex).toBe(false);
    expect(params.withRomIdIndex).toBe(false);
    // The total still lands: the backend falls back to a plain COUNT when
    // the id index is skipped, and that is all the caller needs to size its
    // virtual scroller.
    expect(store.total).toBe(12);
    expect(store.metadataLoaded).toBe(true);
  });

  it("requests every sidecar by default", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();

    const params = getRoms.mock.calls[0]![0];
    expect(params.withCharIndex).toBeUndefined();
    expect(params.withRomIdIndex).toBeUndefined();
    expect(params.withTotal).toBeUndefined();
  });

  it("keeps the sections of a sort without letters", async () => {
    getRoms.mockResolvedValue({
      data: {
        total: 3,
        items: [],
        char_index: { "2024": 0, "2021": 2 },
        rom_id_index: [1, 2, 3],
      },
    });
    const store = storeGalleryRoms();
    store.setOrderBy("created_at");

    await store.fetchInitialMetadata();

    expect(store.charIndex).toEqual({ "2024": 0, "2021": 2 });
    expect(store.charIndexOrderBy).toBe("created_at");
  });

  it("keeps the char index's order until a new sort's result applies", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: { a: 0 }, rom_id_index: [1] },
    });
    const store = storeGalleryRoms();
    store.setOrderBy("name");
    await store.fetchInitialMetadata();

    store.setOrderBy("created_at");

    expect(store.charIndexOrderBy).toBe("name");
  });

  it("fetches the filter values once per scope", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    getFilterValues.mockResolvedValue({
      data: { genres: ["RPG"], platforms: [] },
    });
    const galleryFilter = storeGalleryFilter();
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    expect(galleryFilter.filterGenres).toEqual([]);

    await store.fetchFilterValues();
    expect(getFilterValues).toHaveBeenCalledTimes(1);
    expect(getFilterValues.mock.calls[0]![0]).toMatchObject({
      searchTerm: null,
    });
    expect(galleryFilter.filterGenres).toEqual(["RPG"]);

    // A filter or sort change replaces the result but keeps its scope.
    store.resultEpoch += 1;
    await store.fetchFilterValues();
    expect(getFilterValues).toHaveBeenCalledTimes(1);

    store.resultParams = { ...store.resultParams!, searchTerm: "zelda" };
    await store.fetchFilterValues();
    expect(getFilterValues).toHaveBeenCalledTimes(2);
    expect(getFilterValues.mock.calls[1]![0]).toMatchObject({
      searchTerm: "zelda",
    });
  });

  it("empties another scope's lists while the new ones load", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    getFilterValues.mockResolvedValue({
      data: { genres: ["RPG"], platforms: [] },
    });
    const galleryFilter = storeGalleryFilter();
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    await store.fetchFilterValues();
    const pending = deferred();
    getFilterValues.mockReturnValue(pending.promise);

    store.resultParams = { ...store.resultParams!, searchTerm: "zelda" };
    const fetching = store.fetchFilterValues();

    expect(galleryFilter.filterGenres).toEqual([]);
    pending.resolve({ data: { genres: ["Action"], platforms: [] } });
    await fetching;
    expect(galleryFilter.filterGenres).toEqual(["Action"]);
  });

  it("drops an in-flight fetch for a superseded scope", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    const galleryFilter = storeGalleryFilter();
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    const stale = deferred();
    const current = deferred();
    getFilterValues
      .mockReturnValueOnce(stale.promise)
      .mockReturnValueOnce(current.promise);

    const first = store.fetchFilterValues();
    store.resultParams = { ...store.resultParams!, searchTerm: "zelda" };
    const second = store.fetchFilterValues();

    expect(getFilterValues).toHaveBeenCalledTimes(2);
    expect(getFilterValues.mock.calls[0]![0].signal.aborted).toBe(true);
    current.resolve({ data: { genres: ["Action"], platforms: [] } });
    stale.resolve({ data: { genres: ["RPG"], platforms: [] } });
    await Promise.all([first, second]);
    expect(galleryFilter.filterGenres).toEqual(["Action"]);

    await store.fetchFilterValues();
    expect(getFilterValues).toHaveBeenCalledTimes(2);
  });

  it("flags the filter values as loading until the current scope's request settles", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    const stale = deferred();
    const current = deferred();
    getFilterValues
      .mockReturnValueOnce(stale.promise)
      .mockReturnValueOnce(current.promise)
      .mockRejectedValueOnce(new Error("boom"));
    vi.spyOn(console, "error").mockImplementation(() => {});

    const first = store.fetchFilterValues();
    expect(store.filterValuesLoading).toBe(true);
    store.resultParams = { ...store.resultParams!, searchTerm: "zelda" };
    const second = store.fetchFilterValues();
    stale.resolve({ data: { genres: ["RPG"], platforms: [] } });
    await first;
    expect(store.filterValuesLoading).toBe(true);

    current.resolve({ data: { genres: ["Action"], platforms: [] } });
    await second;
    expect(store.filterValuesLoading).toBe(false);

    store.resultParams = { ...store.resultParams!, searchTerm: "mario" };
    await store.fetchFilterValues();
    expect(store.filterValuesLoading).toBe(false);
  });

  it("clears the loading flag when a gallery reset aborts the request", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    getFilterValues.mockImplementationOnce(
      ({ signal }: { signal: AbortSignal }) =>
        new Promise((_, reject) =>
          signal.addEventListener("abort", () =>
            reject(new axios.CanceledError()),
          ),
        ),
    );

    const fetching = store.fetchFilterValues();
    expect(store.filterValuesLoading).toBe(true);
    store.resetGallery();
    await fetching;
    expect(store.filterValuesLoading).toBe(false);
  });

  it("fetches the filter values again after the library changes", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    getFilterValues.mockResolvedValue({
      data: { genres: ["RPG"], platforms: [] },
    });
    const galleryFilter = storeGalleryFilter();
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    await store.fetchFilterValues();

    store.invalidateWindows();
    await store.fetchInitialMetadata();
    await store.fetchFilterValues();

    expect(getFilterValues).toHaveBeenCalledTimes(2);
    expect(galleryFilter.filterGenres).toEqual(["RPG"]);
  });

  it("keeps an in-flight filter values fetch through a refresh of its scope", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    const galleryFilter = storeGalleryFilter();
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    const pending = deferred();
    getFilterValues.mockReturnValue(pending.promise);

    const fetching = store.fetchFilterValues();
    galleryFilter.setFilterFavorites(true);
    await store.refreshResults();
    await store.fetchFilterValues();

    expect(getFilterValues).toHaveBeenCalledTimes(1);
    expect(getFilterValues.mock.calls[0]![0].signal.aborted).toBe(false);
    pending.resolve({ data: { genres: ["RPG"], platforms: [] } });
    await fetching;
    expect(galleryFilter.filterGenres).toEqual(["RPG"]);
  });

  it("reads a platform logic with no platform as the same scope", async () => {
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    getFilterValues.mockResolvedValue({
      data: { genres: ["RPG"], platforms: [] },
    });
    const store = storeGalleryRoms();
    await store.fetchInitialMetadata();
    await store.fetchFilterValues();

    store.resultParams = { ...store.resultParams!, platformsLogic: "none" };
    await store.fetchFilterValues();

    expect(getFilterValues).toHaveBeenCalledTimes(1);
  });

  it("does not fetch the filter values before the bootstrap", async () => {
    const store = storeGalleryRoms();

    await store.fetchFilterValues();

    expect(getFilterValues).not.toHaveBeenCalled();
  });

  it("coerces null or missing filter_value lists from the API", async () => {
    // Publishers and developers are omitted, as an older API sends them.
    getRoms.mockResolvedValue({
      data: { total: 1, items: [], char_index: {}, rom_id_index: [] },
    });
    getFilterValues.mockResolvedValue({
      data: {
        genres: null,
        franchises: null,
        collections: null,
        companies: null,
        age_ratings: null,
        regions: null,
        languages: null,
        player_counts: null,
        tags: null,
        platforms: null,
      },
    });
    storePlatforms().set([
      platformFixture({ slug: "snes", name: "Super Nintendo", rom_count: 1 }),
    ]);
    const galleryFilter = storeGalleryFilter();
    galleryFilter.setFilterGenres(["RPG"]);
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    await store.fetchFilterValues();

    // The fetches swallow errors, so this proves nothing threw midway.
    expect(store.metadataLoaded).toBe(true);
    expect(galleryFilter.filterPlatforms).toEqual([]);
    expect(galleryFilter.filterGenres).toEqual([]);
    expect(galleryFilter.filterDevelopers).toEqual([]);
    expect(galleryFilter.filterTags).toEqual([]);
  });

  it("keeps the bootstrap char_index when the first window skips aggregations", async () => {
    getRoms.mockImplementation((params: { limit?: number }) => {
      // The bootstrap (limit 1) carries the char index; the follow-up
      // window skips it and the backend returns an empty (but truthy) {}.
      if (params.limit === 1) {
        return Promise.resolve({
          data: {
            total: 500,
            items: [],
            char_index: { A: 0, B: 10 },
            rom_id_index: [1, 2, 3],
          },
        });
      }
      return Promise.resolve(windowResponse(500));
    });
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    expect(store.charIndex).toEqual({ A: 0, B: 10 });
    expect(store.metadataLoaded).toBe(true);

    // Window 0 loads with the aggregations skipped; its empty char_index
    // must not wipe what the bootstrap populated (the empty jump strip bug).
    store.syncVisibleWindows([0]);
    await flushPromises();

    const windowCall = getRoms.mock.calls.find(
      (c) => c[0].withCharIndex === false,
    );
    expect(windowCall).toBeTruthy();
    // The follow-up window also opts out of the full-library id-index scan
    // the bootstrap already paid for.
    expect(windowCall?.[0].withRomIdIndex).toBe(false);
    expect(store.charIndex).toEqual({ A: 0, B: 10 });
  });

  // Skipping the id index used to make the backend fall back to a full COUNT,
  // so every scroll batch re-counted the library for a total the page already
  // had (issue #4053).
  it("skips the total on a window the bootstrap already sized", async () => {
    getRoms.mockImplementation((params: { limit?: number }) => {
      if (params.limit === 1) {
        return Promise.resolve({
          data: { total: 500, items: [], char_index: {}, rom_id_index: [] },
        });
      }
      // The backend returns a null total when the count is skipped.
      return Promise.resolve({
        data: { total: null, items: [], char_index: {}, rom_id_index: [] },
      });
    });
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    expect(store.total).toBe(500);

    store.syncVisibleWindows([72]);
    await flushPromises();

    const windowCall = getRoms.mock.calls.find((c) => c[0].offset === 72);
    expect(windowCall?.[0].withTotal).toBe(false);
    // The null total must not blank the size the bootstrap established.
    expect(store.total).toBe(500);
  });

  // The very first window doubles as the bootstrap when nothing has loaded
  // yet, so it still has to bring the total back with it.
  it("asks for the total on the first window when no bootstrap ran", async () => {
    getRoms.mockResolvedValue(windowResponse(300));
    const store = storeGalleryRoms();

    store.syncVisibleWindows([0]);
    await flushPromises();

    expect(getRoms.mock.calls[0]![0].withTotal).toBeUndefined();
    expect(store.total).toBe(300);
  });

  it("loads a window by id once the bootstrap holds the whole id index", async () => {
    const index = Array.from({ length: 150 }, (_, i) => 1000 + i);
    getRoms.mockImplementation(
      (params: { limit?: number; romIds?: number[] }) => {
        if (params.limit === 1) {
          return Promise.resolve({
            data: {
              total: 150,
              items: [],
              char_index: {},
              rom_id_index: index,
            },
          });
        }
        // The second id of the window went missing since the index was built.
        const ids = (params.romIds ?? []).filter((id) => id !== index[73]);
        return Promise.resolve(
          windowResponse(
            null,
            ids.map((id) => romFixture({ id })),
          ),
        );
      },
    );
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    store.syncVisibleWindows([72]);
    await flushPromises();

    const windowCall = getRoms.mock.calls.find((c) => c[0].romIds);
    expect(windowCall?.[0].romIds).toEqual(index.slice(72, 144));
    expect(store.byPosition.get(72)?.id).toBe(index[72]);
    expect(store.byPosition.has(73)).toBe(false);
    expect(store.byPosition.get(74)?.id).toBe(index[74]);
  });

  it("pages by offset when the id index doesn't cover the result", async () => {
    getRoms.mockImplementation((params: { limit?: number }) =>
      Promise.resolve(
        params.limit === 1
          ? {
              data: { total: 500, items: [], char_index: {}, rom_id_index: [] },
            }
          : windowResponse(null),
      ),
    );
    const store = storeGalleryRoms();

    await store.fetchInitialMetadata();
    store.syncVisibleWindows([72]);
    await flushPromises();

    const windowCall = getRoms.mock.calls.find((c) => c[0].offset === 72);
    expect(windowCall?.[0].romIds).toBeUndefined();
  });

  it("does not mark a window loaded when the context is invalidated mid-apply", async () => {
    // Controllable frame yield so we can interleave a context switch between
    // the batched-apply's frames.
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      frames.push(cb);
      return frames.length;
    });

    const first = deferred();
    getRoms.mockImplementation(() => first.promise);
    const store = storeGalleryRoms();

    store.syncVisibleWindows([0]);
    expect(getRoms).toHaveBeenCalledTimes(1);

    // More than one apply batch (APPLY_BATCH_SIZE = 8) so the apply parks on
    // a frame partway through.
    const items = Array.from({ length: 16 }, (_, i) => ({ id: i }));
    first.resolve({
      data: { total: 1000, items, char_index: {}, rom_id_index: [] },
    });
    await flushPromises();
    expect(frames.length).toBeGreaterThan(0);

    // Context switch (filter / sort / scan refresh) while the response is
    // still being applied.
    store.invalidateWindows();

    // Resume the parked frame(s): the apply sees it is no longer current and
    // bails without marking the window loaded.
    while (frames.length > 0) {
      frames.shift()?.(0);
      await flushPromises();
    }
    expect(store.loadedWindows.has(0)).toBe(false);

    // The fresh context must be able to refetch offset 0: not skip it as
    // "already loaded" and strand its cards as permanent skeletons.
    getRoms.mockClear();
    getRoms.mockImplementation(() => deferred().promise);
    store.syncVisibleWindows([0]);
    expect(getRoms).toHaveBeenCalledTimes(1);
  });
});

describe("galleryRoms whole-result fetch", () => {
  beforeEach(() => {
    getRoms.mockReset();
  });

  it("pages through backend-capped pages until a short page", async () => {
    // A full page (the backend's limit cap) forces a second request.
    const fullPage = Array.from({ length: SELECT_ALL_PAGE_SIZE }, (_, i) => ({
      id: i,
    }));
    const lastPage = [
      { id: SELECT_ALL_PAGE_SIZE },
      { id: SELECT_ALL_PAGE_SIZE + 1 },
    ];
    getRoms.mockImplementation((params: { offset: number }) =>
      Promise.resolve(
        windowResponse(null, params.offset === 0 ? fullPage : lastPage),
      ),
    );
    const store = storeGalleryRoms();
    store.currentSearch = true;

    const roms = await store.fetchAllFilteredRoms();

    expect(roms).toHaveLength(SELECT_ALL_PAGE_SIZE + 2);
    expect(getRoms).toHaveBeenCalledTimes(2);
    expect(getRoms.mock.calls.map((c) => c[0].offset)).toEqual([
      0,
      SELECT_ALL_PAGE_SIZE,
    ]);
    // Whole-result pages skip every sidecar aggregation.
    expect(getRoms.mock.calls[0]![0]).toMatchObject({
      withCharIndex: false,
      withRomIdIndex: false,
      withTotal: false,
    });
    // Loaded windows stay untouched: the result goes to the selection,
    // not into the sparse gallery cache.
    expect(store.byPosition.size).toBe(0);
  });

  it("returns null when the gallery context is invalidated mid-flight", async () => {
    const d = deferred();
    getRoms.mockReturnValue(d.promise);
    const store = storeGalleryRoms();
    store.currentSearch = true;

    const fetching = store.fetchAllFilteredRoms();
    store.invalidateWindows();
    d.resolve(windowResponse(null, [{ id: 1 }]));

    expect(await fetching).toBeNull();
    expect(store.selectingAll).toBe(false);
  });

  it("refuses to fetch off the gallery view", async () => {
    // Without a context the params would describe the whole library.
    const store = storeGalleryRoms();

    expect(await store.fetchAllFilteredRoms()).toBeNull();
    expect(getRoms).not.toHaveBeenCalled();
  });
});

describe("galleryRoms refresh", () => {
  beforeEach(() => {
    getRoms.mockReset();
  });

  function seedOldResult(store: ReturnType<typeof storeGalleryRoms>) {
    store.total = 2;
    store.metadataLoaded = true;
    store.byPosition = new Map([
      [0, romFixture({ id: 1 })],
      [1, romFixture({ id: 2 })],
    ]);
    store.loadedWindows = new Set([0]);
  }

  it("keeps the old result until the new page swaps in", async () => {
    const d = deferred();
    getRoms.mockReturnValue(d.promise);
    const store = storeGalleryRoms();
    seedOldResult(store);

    const refreshing = store.refreshResults();

    expect(store.refreshing).toBe(true);
    expect(store.total).toBe(2);
    expect(store.getRomAt(0)?.id).toBe(1);

    d.resolve(windowResponse(1, [{ id: 9 }]));

    expect(await refreshing).toBe(true);
    expect(store.refreshing).toBe(false);
    expect(store.total).toBe(1);
    expect(store.getRomAt(0)?.id).toBe(9);
    expect(store.getRomAt(1)).toBeNull();
    expect(store.loadedWindows).toEqual(new Set([0]));
  });

  it("fetches the page and its metadata in one request", async () => {
    getRoms.mockResolvedValue(windowResponse(1, [{ id: 9 }]));
    const store = storeGalleryRoms();

    await store.refreshResults();

    expect(getRoms).toHaveBeenCalledTimes(1);
    expect(getRoms.mock.calls[0]![0].withCharIndex).toBeUndefined();
    expect(getRoms.mock.calls[0]![0].offset).toBe(0);
  });

  it("fills the displayed result with its own request while refreshing", () => {
    getRoms.mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    const filter = storeGalleryFilter();
    filter.searchTerm = "mario";
    store.syncVisibleWindows([0]);
    seedOldResult(store);
    store.total = 200;
    getRoms.mockClear();

    filter.searchTerm = "zelda";
    void store.refreshResults();
    store.syncVisibleWindows([100]);

    const [refresh, window] = getRoms.mock.calls.map((c) => c[0]);
    expect(refresh.searchTerm).toBe("zelda");
    expect(window.searchTerm).toBe("mario");
    expect(window.offset).toBe(72);
  });

  it("keeps the displayed id list while refreshing", () => {
    getRoms.mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    store.currentSearch = true;
    seedOldResult(store);
    store.romIdIndex = [1, 2];

    void store.refreshResults();

    expect(store.filteredRomIds).toEqual([1, 2]);
  });

  it("ends the old result's window fetches when the new one swaps in", async () => {
    const refresh = deferred();
    getRoms
      .mockReturnValueOnce(refresh.promise)
      .mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    seedOldResult(store);
    store.total = 200;

    const done = store.refreshResults();
    store.syncVisibleWindows([100]);
    const windowSignal: AbortSignal = getRoms.mock.calls[1]![0].signal;
    refresh.resolve(windowResponse(1, [{ id: 9 }]));
    await done;

    expect(windowSignal.aborted).toBe(true);
    expect(store.pendingWindows.size).toBe(0);
  });

  it("counts each result that replaces the displayed one", async () => {
    getRoms.mockResolvedValue(windowResponse(1, [{ id: 9 }]));
    const store = storeGalleryRoms();
    const start = store.resultEpoch;

    await store.refreshResults();
    expect(store.resultEpoch).toBe(start + 1);

    store.invalidateWindows();
    expect(store.resultEpoch).toBe(start + 2);

    // A superseded refresh replaces nothing.
    const stale = deferred();
    getRoms.mockReturnValueOnce(stale.promise);
    const older = store.refreshResults(() => {});
    await store.refreshResults();
    stale.resolve(windowResponse(1, [{ id: 1 }]));
    await older;
    expect(store.resultEpoch).toBe(start + 3);
  });

  it("builds requests from the live filters once no result is displayed", () => {
    getRoms.mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    const filter = storeGalleryFilter();
    filter.searchTerm = "mario";
    store.syncVisibleWindows([0]);

    filter.searchTerm = "zelda";
    store.invalidateWindows();
    store.syncVisibleWindows([0]);

    expect(getRoms.mock.calls.map((c) => c[0].searchTerm)).toEqual([
      "mario",
      "zelda",
    ]);
  });

  it("lets a newer refresh supersede an older one", async () => {
    const first = deferred();
    const second = deferred();
    getRoms
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const store = storeGalleryRoms();

    const older = store.refreshResults();
    const newer = store.refreshResults();
    first.resolve(windowResponse(1, [{ id: 1 }]));
    second.resolve(windowResponse(1, [{ id: 2 }]));

    expect(await older).toBe(false);
    expect(await newer).toBe(true);
    expect(store.getRomAt(0)?.id).toBe(2);
  });

  it("runs the swap through the commit and skips it once superseded", async () => {
    getRoms.mockResolvedValueOnce(windowResponse(1, [{ id: 9 }]));
    const store = storeGalleryRoms();
    seedOldResult(store);
    let deferredApply: (() => boolean) | undefined;

    const older = store.refreshResults((apply) => {
      deferredApply = apply;
    });
    await flushPromises();
    getRoms.mockReturnValue(deferred().promise);
    void store.refreshResults();

    expect(deferredApply!()).toBe(false);
    expect(await older).toBe(false);
    expect(store.getRomAt(0)?.id).toBe(1);
  });

  it("falls back to skeletons when the refresh fails", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    getRoms
      .mockRejectedValueOnce(new Error("boom"))
      .mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    seedOldResult(store);

    expect(await store.refreshResults()).toBe(false);

    expect(store.refreshing).toBe(false);
    expect(store.total).toBe(0);
    expect(store.byPosition.size).toBe(0);
    expect(store.initialFetching).toBe(true);
  });

  it("drops the old result when the gallery unmounts mid-refresh", () => {
    getRoms.mockReturnValue(deferred().promise);
    const store = storeGalleryRoms();
    seedOldResult(store);

    void store.refreshResults();
    store.abortInFlight();

    expect(store.refreshing).toBe(false);
    expect(store.metadataLoaded).toBe(false);
    expect(store.byPosition.size).toBe(0);
  });
});

describe("galleryRoms length filter", () => {
  beforeEach(() => {
    getRoms.mockReset();
    getRoms.mockImplementation(() => Promise.resolve(windowResponse()));
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });

  it("sends the hour bounds to the API as seconds", () => {
    storeGalleryFilter().setSelectedFilterLengthHours(5, 20);

    storeGalleryRoms().syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].hltbMainStoryMin).toBe(5 * 3600);
    expect(getRoms.mock.calls[0]![0].hltbMainStoryMax).toBe(20 * 3600);
  });

  it("leaves an open end of the range unset", () => {
    storeGalleryFilter().setSelectedFilterLengthHours(null, 10);

    storeGalleryRoms().syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].hltbMainStoryMin).toBeNull();
    expect(getRoms.mock.calls[0]![0].hltbMainStoryMax).toBe(10 * 3600);
  });
});

describe("galleryRoms release year, rating and size filters", () => {
  beforeEach(() => {
    getRoms.mockReset();
    getRoms.mockImplementation(() => Promise.resolve(windowResponse()));
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });

  it("sends the release year bounds to the API", () => {
    storeGalleryFilter().setSelectedFilterReleaseYears(1990, null);

    storeGalleryRoms().syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].releaseYearMin).toBe(1990);
    expect(getRoms.mock.calls[0]![0].releaseYearMax).toBeNull();
  });

  it("sends the rating and size bounds to the API", () => {
    storeGalleryFilter().setSelectedFilterRating(80, 95);
    storeGalleryFilter().setSelectedFilterSizeBytes(1, 1024);

    storeGalleryRoms().syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0]).toMatchObject({
      averageRatingMin: 80,
      averageRatingMax: 95,
      fsSizeBytesMin: 1,
      fsSizeBytesMax: 1024,
    });
  });
});

describe("galleryRoms platform exclusion", () => {
  beforeEach(() => {
    getRoms.mockReset();
    getRoms.mockImplementation(() => Promise.resolve(windowResponse()));
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });

  it("sends the multi-select's logic with its platforms", () => {
    const filter = storeGalleryFilter();
    filter.setSelectedFilterPlatforms([platformFixture({ id: 4 })]);
    filter.setPlatformsLogic("none");

    storeGalleryRoms().syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].platformIds).toEqual([4]);
    expect(getRoms.mock.calls[0]![0].platformsLogic).toBe("none");
  });

  it("always includes the platform of a platform route", () => {
    const filter = storeGalleryFilter();
    filter.setSelectedFilterPlatforms([platformFixture({ id: 4 })]);
    filter.setPlatformsLogic("none");
    const roms = storeGalleryRoms();
    roms.setCurrentPlatform(platformFixture({ id: 9 }));

    roms.syncVisibleWindows([0]);

    expect(getRoms.mock.calls[0]![0].platformIds).toEqual([9]);
    expect(getRoms.mock.calls[0]![0].platformsLogic).toBe("any");
  });
});

describe("galleryRoms relevance order", () => {
  beforeEach(() => {
    getRoms.mockReset();
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });

  async function answeredWith(charIndex: Record<string, number>, total = 5) {
    getRoms.mockResolvedValue({
      data: { total, items: [], char_index: charIndex, rom_id_index: [] },
    });
    setActivePinia(createPinia());
    const store = storeGalleryRoms();
    store.setOrderBy(null);
    await store.fetchInitialMetadata();
    return store;
  }

  it("reads an unset sort answered without letters as relevance", async () => {
    const store = await answeredWith({});

    expect(store.effectiveOrderBy).toBeNull();
  });

  it("reads an unset sort answered with letters as the name order", async () => {
    const store = await answeredWith({ a: 0 });

    expect(store.effectiveOrderBy).toBe("name");
  });

  it("keeps the answer through a refetch, so the controls don't flicker", async () => {
    const store = await answeredWith({});

    store.invalidateWindows();

    expect(store.effectiveOrderBy).toBeNull();
  });

  it("reads an empty result or a picked sort as no relevance", async () => {
    expect((await answeredWith({}, 0)).effectiveOrderBy).toBe("name");

    const sorted = await answeredWith({});
    sorted.setOrderBy("fs_size_bytes");
    expect(sorted.effectiveOrderBy).toBe("fs_size_bytes");
  });

  it("clears the direction along with the sort key", () => {
    const store = storeGalleryRoms();
    store.setOrderBy("name");
    store.setOrderDir("desc");

    store.setOrderBy(null);

    expect(store.orderBy).toBeNull();
    expect(store.orderDir).toBe("asc");
  });
});

describe("orderSupportsLetters", () => {
  // The backend indexes first letters off a text column only, so every other
  // order answers with an empty char_index. Spelling out every key means a new
  // sort key fails here until someone says which kind it is.
  const EXPECTED: Record<GalleryOrderKey, boolean> = {
    name: true,
    fs_name: true,
    platform_id: false,
    fs_size_bytes: false,
    created_at: false,
    updated_at: false,
    first_release_date: false,
    average_rating: false,
    hltb_main_story: false,
    last_played: false,
  };

  it.each(Object.entries(EXPECTED))("answers for %s", (key, expected) => {
    expect(orderSupportsLetters(key as GalleryOrderKey)).toBe(expected);
  });
});
