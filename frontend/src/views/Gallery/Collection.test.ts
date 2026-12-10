/* eslint-disable vue/one-component-per-file */
import { flushPromises, mount } from "@vue/test-utils";
import { AxiosError } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick, ref } from "vue";
import storeAuth from "@/stores/auth";
import storeCollections, {
  type Collection,
  type SmartCollection,
  type VirtualCollection,
} from "@/stores/collections";
import storeGalleryRoms from "@/stores/galleryRoms";
import type { SimpleRom } from "@/stores/roms";
import { collectionFixture } from "@/utils/collection.fixtures";
import { romFixture } from "@/utils/rom.fixtures";
import { userFixture } from "@/utils/user.fixtures";
import CollectionView from "./Collection.vue";

const {
  getCollection,
  getRandomRom,
  getRoms,
  getVirtualCollection,
  push,
  replace,
  routeGuards,
  snackbarError,
  snackbarInfo,
} = vi.hoisted(() => ({
  getCollection: vi.fn(),
  getRandomRom: vi.fn(),
  getRoms: vi.fn(),
  getVirtualCollection: vi.fn(),
  push: vi.fn(),
  replace: vi.fn(),
  routeGuards: [] as ((
    to: { name: string; path: string; params: Record<string, string> },
    from: { name: string; path: string; params: Record<string, string> },
  ) => unknown)[],
  snackbarError: vi.fn(),
  snackbarInfo: vi.fn(),
}));

vi.mock("vue-i18n");

// The query is reactive, like the real route's, so a test can change it.
const { routeState } = await vi.hoisted(async () => {
  const { reactive } = await import("vue");
  return {
    routeState: {
      name: "collection",
      path: "/collection/1",
      params: { collection: "1" } as Record<string, string>,
      query: reactive<Record<string, string>>({}),
    },
  };
});

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRoute: () => routeState,
  useRouter: () => ({ push, replace, currentRoute: { value: routeState } }),
  // Captured rather than dropped: calling the guard is how a test moves
  // the view to another collection, which is what the stale check watches.
  onBeforeRouteUpdate: vi.fn((guard) => routeGuards.push(guard)),
}));

vi.mock("@/plugins/router", () => ({
  ROUTES: { ROM: "rom", COLLECTIONS: "collections" },
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRandomRom, getRoms, bulkDownloadRoms: vi.fn() },
}));

vi.mock("@/services/api/collection", () => ({
  default: {
    deleteCollection: vi.fn(),
    getCollection,
    getVirtualCollection,
    getSmartCollection: vi.fn(),
  },
}));

vi.mock("@/lib", () => ({
  RDivider: defineComponent({ template: "<hr />" }),
}));

vi.mock("@/components/Gallery/GalleryShell.vue", () => ({
  default: defineComponent({
    setup(_props, { expose }) {
      expose({ applyRestoredScroll: vi.fn() });
    },
    template: "<main><slot name='header' /></main>",
  }),
}));

vi.mock("@/components/Gallery/CollectionHead.vue", () => ({
  default: defineComponent({
    props: { collection: { type: Object, default: null } },
    emits: ["random"],
    template: `<header><span class="rom-count">{{ collection?.rom_count }}</span><button class="random" @click="$emit('random')" /></header>`,
  }),
}));

vi.mock("@/components/Gallery/CollectionSettingsTab.vue", () => ({
  default: defineComponent({ template: "<div class='settings-tab' />" }),
}));

vi.mock("@/composables/useCan", () => ({
  useCan: () => ref(true),
}));

vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => vi.fn().mockResolvedValue(false),
}));

vi.mock("@/composables/usePageTitle", () => ({
  usePageTitle: vi.fn(),
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError, info: snackbarInfo }),
}));

vi.mock("@/composables/useWebpSupport", () => ({
  useWebpSupport: () => ({
    supportsWebp: ref(false),
    toWebp: (url: string) => url,
  }),
}));

function collection(id: number): Collection {
  return collectionFixture({ id, name: `Collection ${id}`, rom_count: 9000 });
}

function virtualCollection(romCount: number): VirtualCollection {
  return {
    id: "collection-zelda",
    name: "The Legend of Zelda",
    rom_count: romCount,
  } as VirtualCollection;
}

function rom(id: number): SimpleRom {
  return romFixture({ id, name: "Chrono Trigger" });
}

async function mountView() {
  const galleryRoms = storeGalleryRoms();
  vi.spyOn(galleryRoms, "fetchInitialMetadata").mockResolvedValue();

  const wrapper = mount(CollectionView);
  await flushPromises();
  // Only what the button does is under test, not the view's own load flow.
  getRoms.mockClear();
  return wrapper;
}

/** Drive the captured route guards the way vue-router does: both `to` and
 *  `from`, each carrying the path the guard compares. */
/** A sort / filter / search change: same path, new query. */
function runQueryOnlyGuards() {
  const at = {
    name: routeState.name,
    path: `/collection/${routeState.params.collection}`,
    params: { ...routeState.params },
  };
  routeGuards.forEach((guard) => guard({ ...at }, { ...at }));
}

function runRouteGuards(name: string, collection: string) {
  const from = {
    name: routeState.name,
    path: `/collection/${routeState.params.collection}`,
    params: { ...routeState.params },
  };
  routeState.name = name;
  routeState.params = { collection };
  const to = {
    name,
    path: `/collection/${collection}`,
    params: { collection },
  };
  routeGuards.forEach((guard) => guard(to, from));
}

describe("Collection view random rom", () => {
  beforeEach(() => {
    routeGuards.length = 0;
    routeState.name = "collection";
    routeState.params = { collection: "1" };
    getRoms.mockResolvedValue({ data: { items: [], total: 0 } });
    getCollection.mockImplementation((id: number) =>
      Promise.resolve({ data: collection(id) }),
    );
    storeCollections().setCollections([collection(1), collection(2)]);
  });

  it("resolves a pick with a single scoped request", async () => {
    // Issue #4068: the pick used to cost a count request plus a fetch at a
    // random offset, and a scoped request is never cached, so the whole
    // collection was re-walked on every click.
    getRandomRom.mockResolvedValue({ data: rom(42) });

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(getRandomRom).toHaveBeenCalledTimes(1);
    expect(getRandomRom).toHaveBeenCalledWith({ collectionId: 1 });
    expect(getRoms).not.toHaveBeenCalled();
    expect(push).toHaveBeenCalledWith({ name: "rom", params: { rom: 42 } });
  });

  it("scopes the pick to a virtual collection", async () => {
    routeState.name = "virtual-collection";
    routeState.params = { collection: "genre-rpg" };
    storeCollections().setVirtualCollections([
      { id: "genre-rpg", name: "RPG", rom_count: 12 } as VirtualCollection,
    ]);
    getRandomRom.mockResolvedValue({ data: rom(7) });

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(getRandomRom).toHaveBeenCalledWith({
      virtualCollectionId: "genre-rpg",
    });
  });

  it("scopes the pick to a smart collection", async () => {
    routeState.name = "smart-collection";
    routeState.params = { collection: "5" };
    storeCollections().setSmartCollection([
      { id: 5, name: "Unplayed", rom_count: 12 } as SmartCollection,
    ]);
    getRandomRom.mockResolvedValue({ data: rom(7) });

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(getRandomRom).toHaveBeenCalledWith({ smartCollectionId: 5 });
  });

  it("reports an empty collection without navigating", async () => {
    getRandomRom.mockResolvedValue({ data: null });

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(snackbarInfo).toHaveBeenCalledWith("collection.empty");
    expect(push).not.toHaveBeenCalled();
  });

  it("reports a failed pick without navigating", async () => {
    getRandomRom.mockRejectedValue(new Error("boom"));

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(snackbarError).toHaveBeenCalledWith("platform.random-rom-error");
    expect(push).not.toHaveBeenCalled();
  });

  it("drops a pick that lands after the view moved to another collection", async () => {
    let resolvePick: (value: { data: SimpleRom }) => void = () => {};
    getRandomRom.mockReturnValue(
      new Promise((resolve) => {
        resolvePick = resolve;
      }),
    );

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");

    runRouteGuards("collection", "2");
    await flushPromises();

    resolvePick({ data: rom(42) });
    await flushPromises();

    // The pick belongs to the collection the user left, so following it
    // would drop them into a game from a gallery they closed.
    expect(push).not.toHaveBeenCalled();
  });

  it("stays quiet when a pick fails after the view moved to another collection", async () => {
    let failPick: (reason: Error) => void = () => {};
    getRandomRom.mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        failPick = reject;
      }),
    );

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");

    runRouteGuards("collection", "2");
    await flushPromises();

    failPick(new Error("boom"));
    await flushPromises();

    expect(snackbarError).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();

    // The button still works on the collection the user landed on.
    getRandomRom.mockResolvedValue({ data: rom(7) });
    await wrapper.get("button.random").trigger("click");
    await flushPromises();

    expect(push).toHaveBeenCalledWith({ name: "rom", params: { rom: 7 } });
  });

  // Issue #4114: leaving for a route that is not another gallery leaves
  // `currentCollection` set, so the id check alone cannot tell that the user
  // walked away.
  it("drops a pick that lands after the user left the gallery", async () => {
    let resolvePick: (value: { data: SimpleRom }) => void = () => {};
    getRandomRom.mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePick = resolve;
      }),
    );

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");

    wrapper.unmount();

    resolvePick({ data: rom(42) });
    await flushPromises();

    expect(push).not.toHaveBeenCalled();
  });

  it("stays quiet when a pick fails after the user left the gallery", async () => {
    let failPick: (reason: Error) => void = () => {};
    getRandomRom.mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        failPick = reject;
      }),
    );

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");

    wrapper.unmount();

    failPick(new Error("boom"));
    await flushPromises();

    expect(snackbarError).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("ignores a click while a pick is in flight", async () => {
    let resolvePick: (value: { data: SimpleRom }) => void = () => {};
    getRandomRom.mockReturnValue(
      new Promise((resolve) => {
        resolvePick = resolve;
      }),
    );

    const wrapper = await mountView();
    await wrapper.get("button.random").trigger("click");
    await wrapper.get("button.random").trigger("click");

    expect(getRandomRom).toHaveBeenCalledTimes(1);

    resolvePick({ data: rom(42) });
    await flushPromises();
    expect(push).toHaveBeenCalledTimes(1);
  });
});

// Opens collection 1. `collection()` caches 9000 ROMs, so any other count came
// from the server.
function openCachedCollection() {
  routeGuards.length = 0;
  routeState.name = "collection";
  routeState.params = { collection: "1" };
  getRoms.mockResolvedValue({ data: { items: [], total: 0 } });
  getCollection.mockImplementation((id: number) =>
    Promise.resolve({ data: collection(id) }),
  );
  storeCollections().setCollections([collection(1)]);
}

// The store's lists load once per session, so a cached ROM count disagrees
// with the gallery below it.
describe("Collection view freshness", () => {
  beforeEach(openCachedCollection);

  it("renders the count the server returns, not the cached one", async () => {
    getCollection.mockResolvedValue({
      data: { ...collection(1), rom_count: 12 },
    });

    const wrapper = await mountView();

    expect(getCollection).toHaveBeenCalledWith(1);
    expect(wrapper.get(".rom-count").text()).toBe("12");
  });

  it("re-reads the virtual collection being opened", async () => {
    routeState.name = "virtual-collection";
    routeState.params = { collection: "collection-zelda" };
    storeCollections().setVirtualCollections([virtualCollection(4)]);
    getVirtualCollection.mockResolvedValue({ data: virtualCollection(5) });

    const wrapper = await mountView();

    expect(getVirtualCollection).toHaveBeenCalledWith("collection-zelda");
    expect(wrapper.get(".rom-count").text()).toBe("5");
  });

  // What a finished scan does: the store refetches, and the open page has to
  // follow it.
  it("adopts the store's copy when a refresh replaces it", async () => {
    routeState.name = "virtual-collection";
    routeState.params = { collection: "collection-zelda" };
    const collections = storeCollections();
    collections.setVirtualCollections([virtualCollection(4)]);
    getVirtualCollection.mockResolvedValue({ data: virtualCollection(4) });

    const wrapper = await mountView();
    collections.setVirtualCollections([virtualCollection(5)]);
    await nextTick();

    expect(wrapper.get(".rom-count").text()).toBe("5");
  });

  it("ignores a read that lands after the route moved on", async () => {
    let settleFirst!: (value: { data: Collection }) => void;
    getCollection.mockReturnValueOnce(
      new Promise((resolve) => {
        settleFirst = resolve;
      }),
    );

    const galleryRoms = storeGalleryRoms();
    vi.spyOn(galleryRoms, "fetchInitialMetadata").mockResolvedValue();
    const wrapper = mount(CollectionView);

    getCollection.mockResolvedValueOnce({
      data: { ...collection(2), rom_count: 22 },
    });
    runRouteGuards("collection", "2");
    await flushPromises();

    settleFirst({ data: { ...collection(1), rom_count: 11 } });
    await flushPromises();

    expect(wrapper.get(".rom-count").text()).toBe("22");
  });

  // A 404 answers, unlike a failed read, so the cached copy must not keep a
  // deleted collection on screen.
  it("shows not-found when the server says the collection is gone", async () => {
    getCollection.mockRejectedValue(
      Object.assign(new AxiosError("HTTP 404"), { response: { status: 404 } }),
    );

    const wrapper = await mountView();

    expect(wrapper.find(".rom-count").exists()).toBe(false);
    expect(storeCollections().allCollections).toEqual([]);
  });

  it("falls back to the cached copy when the re-read fails", async () => {
    getCollection.mockRejectedValue(new Error("offline"));

    const wrapper = await mountView();

    expect(wrapper.get(".rom-count").text()).toBe("9000");
  });
});

describe("Collection view query-only navigation", () => {
  beforeEach(openCachedCollection);

  it("does not re-read or reset the collection when only the query changes", async () => {
    const galleryRoms = storeGalleryRoms();
    const wrapper = await mountView();
    getCollection.mockClear();
    const resetGallery = vi.spyOn(galleryRoms, "resetGallery");

    runQueryOnlyGuards();
    await flushPromises();

    expect(getCollection).not.toHaveBeenCalled();
    expect(resetGallery).not.toHaveBeenCalled();
    expect(wrapper.get(".rom-count").text()).toBe("9000");
  });
});

describe("Collection view opened from a platforms link", () => {
  beforeEach(openCachedCollection);

  afterEach(() => {
    delete routeState.query.platforms;
  });

  it("fetches only once the platform list has loaded", async () => {
    routeState.query.platforms = "1,2";
    const galleryRoms = storeGalleryRoms();
    let release = () => {};
    vi.spyOn(galleryRoms, "awaitPlatforms").mockImplementation(
      () => new Promise<void>((resolve) => (release = resolve)),
    );
    const fetchInitialMetadata = vi
      .spyOn(galleryRoms, "fetchInitialMetadata")
      .mockResolvedValue();

    mount(CollectionView);
    await flushPromises();
    expect(fetchInitialMetadata).not.toHaveBeenCalled();

    release();
    await flushPromises();
    expect(fetchInitialMetadata).toHaveBeenCalledTimes(1);
  });

  it("fetches nothing once the page is left while still waiting", async () => {
    routeState.query.platforms = "1";
    const galleryRoms = storeGalleryRoms();
    let release = () => {};
    vi.spyOn(galleryRoms, "awaitPlatforms").mockImplementation(
      () => new Promise<void>((resolve) => (release = resolve)),
    );
    const fetchInitialMetadata = vi
      .spyOn(galleryRoms, "fetchInitialMetadata")
      .mockResolvedValue();

    const wrapper = mount(CollectionView);
    await flushPromises();
    wrapper.unmount();
    release();
    await flushPromises();

    expect(fetchInitialMetadata).not.toHaveBeenCalled();
  });

  it("does not wait for platforms when the link names none", async () => {
    const awaitPlatforms = vi.spyOn(storeGalleryRoms(), "awaitPlatforms");

    await mountView();

    expect(awaitPlatforms).not.toHaveBeenCalled();
  });
});

describe("Collection view settings deep link", () => {
  beforeEach(() => {
    routeGuards.length = 0;
    routeState.name = "collection";
    routeState.params = { collection: "1" };
    routeState.query.tab = "settings";
    getRoms.mockResolvedValue({ data: { items: [], total: 0 } });
    storeAuth().setCurrentUser(
      userFixture({ id: 5, oauth_scopes: ["collections.write"] }),
    );
  });

  afterEach(() => {
    delete routeState.query.tab;
  });

  function ownedBy(id: number, userId: number): Collection {
    return { ...collection(id), user_id: userId };
  }

  function openOwnedBy(userId: number) {
    const owned = ownedBy(1, userId);
    storeCollections().setCollections([owned]);
    getCollection.mockResolvedValue({ data: owned });
  }

  it("opens Settings once an owned collection loads", async () => {
    openOwnedBy(5);

    const wrapper = await mountView();

    expect(wrapper.find(".settings-tab").exists()).toBe(true);
  });

  it("falls back to Library on a collection the user doesn't own", async () => {
    openOwnedBy(6);

    const wrapper = await mountView();

    expect(wrapper.find(".settings-tab").exists()).toBe(false);
    expect(wrapper.find(".rom-count").exists()).toBe(true);
    expect(replace).toHaveBeenCalledWith({ path: "/collection/1", query: {} });
  });

  it("keeps a Settings link to the next collection while it loads", async () => {
    delete routeState.query.tab;
    const notOwned = ownedBy(1, 6);
    const owned = ownedBy(2, 5);
    storeCollections().setCollections([notOwned, owned]);
    let resolveNext!: (value: { data: Collection }) => void;
    getCollection.mockImplementation((id: number) =>
      id === 1
        ? Promise.resolve({ data: notOwned })
        : new Promise((resolve) => (resolveNext = resolve)),
    );

    const wrapper = await mountView();
    routeState.query.tab = "settings";
    runRouteGuards("collection", "2");
    await nextTick();
    resolveNext({ data: owned });
    await flushPromises();

    expect(wrapper.find(".settings-tab").exists()).toBe(true);
  });
});
