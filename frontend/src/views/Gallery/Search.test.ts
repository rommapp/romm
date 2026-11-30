import { flushPromises, shallowMount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import type { GalleryItem } from "@/composables/useGalleryVirtualItems";
import { RTag, RVirtualScroller } from "@/lib";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";
import { platformFixture } from "@/utils/platform.fixtures";
import SearchView from "./Search.vue";

const { getRoms, getPlatforms } = vi.hoisted(() => ({
  getRoms: vi.fn(),
  getPlatforms: vi.fn(),
}));

vi.mock("vue-i18n");

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  onBeforeRouteUpdate: vi.fn(),
  onBeforeRouteLeave: vi.fn(),
}));

vi.mock("@/services/api/rom", () => ({
  default: { getRoms, getFilterValues: vi.fn() },
}));

vi.mock("@/services/api/platform", () => ({ default: { getPlatforms } }));

const platforms = [platformFixture({ id: 1 }), platformFixture({ id: 2 })];

/** Holds the platform list back until the test releases it. */
function slowPlatformList() {
  let release = () => {};
  getPlatforms.mockImplementation(
    () =>
      new Promise((resolve) => {
        release = () => resolve({ data: platforms });
      }),
  );
  return () => release();
}

/** Mount `/search` at `url` while the app shell is still loading platforms. */
async function openSearch(url: string, stubs: Record<string, object> = {}) {
  // The app shell reports its own failure; the test only needs it started.
  storePlatforms()
    .fetchPlatforms()
    .catch(() => {});
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/search", component: { template: "<div />" } }],
  });
  await router.push(url);
  const wrapper = shallowMount(SearchView, {
    global: { plugins: [router], stubs: { GalleryShell: false, ...stubs } },
  });
  await flushPromises();
  return wrapper;
}

const requestedPlatforms = () =>
  getRoms.mock.calls.map(([params]) => params.platformIds);

describe("Search opened from a link", () => {
  beforeEach(() => {
    getRoms.mockReset();
    getPlatforms.mockReset();
    getRoms.mockResolvedValue({
      data: { total: 0, items: [], char_index: {}, rom_id_index: [] },
    });
  });

  it("asks for the gallery once, with the link's platforms", async () => {
    const releasePlatforms = slowPlatformList();

    await openSearch("/search?platforms=1,2");

    expect(getRoms).not.toHaveBeenCalled();

    releasePlatforms();
    await flushPromises();

    expect(requestedPlatforms()).toEqual([[1, 2]]);
  });

  it("shows loading rather than an empty result while it waits", async () => {
    const releasePlatforms = slowPlatformList();

    const wrapper = await openSearch("/search?platforms=1,2");
    const shown = () =>
      (
        wrapper.findComponent(RVirtualScroller).props("items") as GalleryItem[]
      ).map((item) => item.kind);

    expect(storeGalleryRoms().awaitingPlatforms).toBe(true);
    expect(shown()).toContain("skeleton-row");
    expect(shown()).not.toContain("empty");

    releasePlatforms();
    await flushPromises();

    expect(storeGalleryRoms().awaitingPlatforms).toBe(false);
    expect(shown()).toContain("empty");
  });

  it("shows no result count until the link's result is in", async () => {
    const releasePlatforms = slowPlatformList();
    let answer = () => {};
    getRoms.mockImplementation(
      () =>
        new Promise((resolve) => {
          answer = () =>
            resolve({
              data: { total: 3, items: [], char_index: {}, rom_id_index: [] },
            });
        }),
    );
    const passSlot = (name: string) => ({
      template: `<div><slot name="${name}" /></div>`,
    });

    const wrapper = await openSearch("/search?platforms=1,2", {
      RVirtualScroller: passSlot("prepend"),
      PageHeadBand: passSlot("default"),
      PageHeader: passSlot("count"),
    });
    releasePlatforms();
    await flushPromises();

    expect(wrapper.findComponent(RTag).exists()).toBe(false);

    answer();
    await flushPromises();

    expect(wrapper.findComponent(RTag).props("text")).toBe(3);
  });

  it("stops waiting once the gallery is reset", async () => {
    slowPlatformList();
    await openSearch("/search?platforms=1,2");

    storeGalleryRoms().resetGallery();

    expect(storeGalleryRoms().awaitingPlatforms).toBe(false);
  });

  it("asks for nothing once the page is left while still waiting", async () => {
    const releasePlatforms = slowPlatformList();

    const wrapper = await openSearch("/search?platforms=1,2");
    wrapper.unmount();
    releasePlatforms();
    await flushPromises();

    expect(getRoms).not.toHaveBeenCalled();
  });

  it("does not wait for platforms when the link names none", async () => {
    slowPlatformList();

    await openSearch("/search?search=zelda");

    expect(requestedPlatforms()).toEqual([null]);
  });

  it("still searches when the platform list fails to load", async () => {
    getPlatforms.mockRejectedValue(new Error("offline"));
    vi.spyOn(console, "error").mockImplementation(() => {});

    await openSearch("/search?platforms=1,2");

    expect(requestedPlatforms()).toEqual([null]);
  });
});
