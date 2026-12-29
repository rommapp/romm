import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick } from "vue";
import storeGalleryFilter from "@/app/stores/galleryFilter";
import { NO_STATUS_FILTER } from "@/app/utils/romStatus";
import FilterDrawer from "./FilterDrawer.vue";

vi.mock("vue-i18n");

const { openSmartCollection } = vi.hoisted(() => ({
  openSmartCollection: vi.fn(),
}));
vi.mock("@/app/components/Gallery/CreateSmartCollectionDialog.vue", () => ({
  default: defineComponent({
    setup(_props, { expose }) {
      expose({ open: openSmartCollection });
    },
    template: "<div />",
  }),
}));

type SelectItem = { title: string; value: string };

function mountDrawer() {
  return mount(FilterDrawer, {
    props: { modelValue: true },
    global: {
      stubs: {
        PlatformSelect: true,
        RDrawer: {
          template:
            "<div><slot name='header' /><slot /><slot name='footer' /></div>",
        },
        RIcon: true,
        RSegmentedControl: true,
        RSelect: true,
        RTextField: true,
      },
    },
  });
}

function statusSelect() {
  const select = mountDrawer()
    .findAllComponents({ name: "RSelect" })
    .find((s) =>
      (s.props("items") as SelectItem[]).some((i) => i.value === "finished"),
    );
  if (!select) throw new Error("status select not rendered");
  return select;
}

describe("FilterDrawer status filter", () => {
  it("offers a no-status option for ROMs without a status", () => {
    const items = statusSelect().props("items") as SelectItem[];

    expect(items).toContainEqual({
      title: "rom.status-none",
      value: NO_STATUS_FILTER,
    });
  });

  it("labels every status with its translation key", () => {
    const items = statusSelect().props("items") as SelectItem[];

    expect(items).toContainEqual({
      title: "rom.status-now-playing",
      value: "now_playing",
    });
    expect(items).toContainEqual({
      title: "rom.status-completed-100",
      value: "completed_100",
    });
    expect(items.every((i) => i.title.startsWith("rom.status-"))).toBe(true);
  });

  it("keeps the no-status option after the filters reset", () => {
    const filter = storeGalleryFilter();
    filter.resetFilters();

    expect(filter.filterStatuses).toContain(NO_STATUS_FILTER);
  });
});

describe("FilterDrawer release year filter", () => {
  function decadeSelect(wrapper: ReturnType<typeof mountDrawer>) {
    return wrapper
      .findAllComponents({ name: "RSelect" })
      .find((s) =>
        (s.props("items") as { value: unknown }[]).some(
          (i) => i.value === 1990,
        ),
      )!;
  }

  it("turns a decade into its first and last year", async () => {
    const filter = storeGalleryFilter();
    const select = decadeSelect(mountDrawer());

    await select.vm.$emit("update:modelValue", 1990);
    expect(filter.selectedReleaseYearMin).toBe(1990);
    expect(filter.selectedReleaseYearMax).toBe(1999);

    await select.vm.$emit("update:modelValue", null);
    expect(filter.selectedReleaseYearMin).toBeNull();
    expect(filter.selectedReleaseYearMax).toBeNull();
  });

  it("drops the decade once the range no longer matches it", async () => {
    const filter = storeGalleryFilter();
    const wrapper = mountDrawer();

    filter.setSelectedFilterReleaseYears(1990, 1999);
    await nextTick();
    expect(decadeSelect(wrapper).props("modelValue")).toBe(1990);

    filter.setSelectedFilterReleaseYears(1995, 1999);
    await nextTick();
    expect(decadeSelect(wrapper).props("modelValue")).toBeNull();
  });
});

describe("FilterDrawer rating filter", () => {
  it("explains what the range hides while it is set, until the reset", async () => {
    const filter = storeGalleryFilter();
    const wrapper = mountDrawer();
    expect(wrapper.text()).not.toContain("hides-unknown");

    filter.setSelectedFilterRating(80, null);
    await nextTick();
    expect(wrapper.text()).toContain("platform.rating-hides-unknown");

    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("platform.reset-filters"))!
      .trigger("click");
    expect(filter.selectedRatingMin).toBeNull();
  });
});

describe("FilterDrawer save as smart collection", () => {
  it("closes the drawer and opens the dialog", async () => {
    storeGalleryFilter().setSelectedFilterReleaseYears(1990, 1999);
    const wrapper = mountDrawer();

    await wrapper
      .findAll("button")
      .find((b) => b.text() === "collection.save-as-smart")!
      .trigger("click");

    expect(wrapper.emitted("update:modelValue")).toEqual([[false]]);
    expect(openSmartCollection).toHaveBeenCalledOnce();
  });
});
