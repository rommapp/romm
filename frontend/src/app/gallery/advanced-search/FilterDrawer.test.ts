import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import storeGalleryFilter from "@/app/stores/galleryFilter";
import { NO_STATUS_FILTER } from "@/app/utils/romStatus";
import FilterDrawer from "./FilterDrawer.vue";

vi.mock("vue-i18n");

type SelectItem = { title: string; value: string };

function statusSelect() {
  const wrapper = mount(FilterDrawer, {
    props: { modelValue: true },
    global: {
      stubs: {
        PlatformSelect: true,
        RDrawer: { template: "<div><slot /><slot name='footer' /></div>" },
        RIcon: true,
        RSegmentedControl: true,
        RSelect: true,
        RTextField: true,
      },
    },
  });
  const select = wrapper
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
