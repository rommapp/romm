import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { defineComponent } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import storeGalleryFilter from "@/app/stores/galleryFilter";
import storePlatforms from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";
import { useGalleryFilterUrl } from "./useGalleryFilterUrl";

async function mountAt(path: string) {
  storePlatforms().set([platformFixture({ id: 3 })]);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/search", component: { render: () => null } }],
  });
  await router.push(path);
  mount(
    defineComponent({
      setup() {
        useGalleryFilterUrl();
        return () => null;
      },
    }),
    { global: { plugins: [router] } },
  );
  await flushPromises();
  return router;
}

describe("useGalleryFilterUrl", () => {
  it("reads values without an operator as matching any of them", async () => {
    const filter = storeGalleryFilter();
    filter.setSelectedFilterReleaseTypes(["hack"]);
    filter.setReleaseTypesLogic("none");

    await mountAt("/search?releaseTypes=hack");

    expect(filter.selectedReleaseTypes).toEqual(["hack"]);
    expect(filter.releaseTypesLogic).toBe("any");
  });

  it("applies the operator the URL names", async () => {
    const filter = storeGalleryFilter();

    await mountAt("/search?genres=RPG&genresLogic=none");

    expect(filter.selectedGenres).toEqual(["RPG"]);
    expect(filter.genresLogic).toBe("none");
  });

  it("keeps an operator picked before any value when another filter changes", async () => {
    const filter = storeGalleryFilter();
    const router = await mountAt("/search");
    filter.setTagsLogic("none");

    await router.push("/search?genres=RPG");
    await flushPromises();

    expect(filter.selectedGenres).toEqual(["RPG"]);
    expect(filter.tagsLogic).toBe("none");
  });
});

describe("useGalleryFilterUrl platforms logic", () => {
  it("reads an exclusion from the URL", async () => {
    await mountAt("/search?platforms=3&platformsLogic=none");

    expect(storeGalleryFilter().platformsLogic).toBe("none");
  });

  it("includes the platforms of a link that names no logic", async () => {
    const router = await mountAt("/search?platforms=3&platformsLogic=none");

    await router.push("/search?platforms=3");
    await flushPromises();

    expect(storeGalleryFilter().platformsLogic).toBe("any");
  });

  it("keeps a toggle picked before any platform", async () => {
    const router = await mountAt("/search");
    storeGalleryFilter().setPlatformsLogic("none");

    await router.push("/search?search=mario");
    await flushPromises();

    expect(storeGalleryFilter().platformsLogic).toBe("none");
  });
});
