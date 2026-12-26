import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import storeGalleryFilter from "@/stores/galleryFilter";
import storePlatforms from "@/stores/platforms";
import { platformFixture } from "@/utils/platform.fixtures";
import { useGalleryFilterUrl } from "./index";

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

describe("useGalleryFilterUrl release year", () => {
  it("reads the range from the URL", async () => {
    await mountAt("/search?yearMin=1990&yearMax=1999");

    const filter = storeGalleryFilter();
    expect(filter.selectedReleaseYearMin).toBe(1990);
    expect(filter.selectedReleaseYearMax).toBe(1999);
  });

  it("ignores a bound that is not a year", async () => {
    await mountAt("/search?yearMin=0&yearMax=abc");

    const filter = storeGalleryFilter();
    expect(filter.selectedReleaseYearMin).toBeNull();
    expect(filter.selectedReleaseYearMax).toBeNull();
  });

  it("writes the range to the URL", async () => {
    const router = await mountAt("/search");

    storeGalleryFilter().setSelectedFilterReleaseYears(1990, 1999);

    await vi.waitFor(() =>
      expect(router.currentRoute.value.query).toMatchObject({
        yearMin: "1990",
        yearMax: "1999",
      }),
    );
  });
});

describe("useGalleryFilterUrl rating and size", () => {
  it("reads the ranges from the URL", async () => {
    await mountAt(
      "/search?ratingMin=79.5&ratingMax=100&sizeMin=0&sizeMax=1024",
    );

    expect(storeGalleryFilter()).toMatchObject({
      selectedRatingMin: 79.5,
      selectedRatingMax: 100,
      selectedSizeMinBytes: 0,
      selectedSizeMaxBytes: 1024,
    });
  });

  it("ignores bounds the API would reject", async () => {
    await mountAt("/search?ratingMin=-1&ratingMax=101&sizeMin=1.5&sizeMax=abc");

    expect(storeGalleryFilter()).toMatchObject({
      selectedRatingMin: null,
      selectedRatingMax: null,
      selectedSizeMinBytes: null,
      selectedSizeMaxBytes: null,
    });
  });

  it("writes the ranges to the URL", async () => {
    const router = await mountAt("/search");

    storeGalleryFilter().setSelectedFilterRating(80, null);
    storeGalleryFilter().setSelectedFilterSizeBytes(null, 1024);

    await vi.waitFor(() =>
      expect(router.currentRoute.value.query).toEqual({
        ratingMin: "80",
        sizeMax: "1024",
      }),
    );
  });
});
