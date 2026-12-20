import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { VirtualCollectionRelationSchema } from "@/__generated__";
import CollectionRelations from "./CollectionRelations.vue";

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    t: (key: string, params?: { n: number }) =>
      params ? `${key}:${params.n}` : key,
  }),
}));
vi.mock("@/plugins/router", () => ({
  ROUTES: { VIRTUAL_COLLECTION: "virtual-collection" },
}));

function rel(
  id: string,
  relation_type: VirtualCollectionRelationSchema["relation_type"],
): VirtualCollectionRelationSchema {
  return { id, name: id, relation_type, rom_count: 3 };
}

function mountRelations(
  parents: VirtualCollectionRelationSchema[],
  subcollections: VirtualCollectionRelationSchema[],
) {
  return mount(CollectionRelations, {
    props: { parents, subcollections },
    global: {
      stubs: {
        RouterLink: { template: "<a><slot /></a>" },
        RChip: { template: "<span><slot /></span>" },
        RButton: { template: "<button><slot /></button>" },
      },
    },
  });
}

describe("CollectionRelations", () => {
  it("renders nothing without relations", () => {
    expect(mountRelations([], []).find(".r-coll-rel").exists()).toBe(false);
  });

  it("groups parents and children by relation type", () => {
    const wrapper = mountRelations(
      [rel("p", "subseries")],
      [rel("a", "spin_off_series"), rel("b", "subseries")],
    );

    const labels = wrapper.findAll(".r-coll-rel__label").map((l) => l.text());

    expect(labels).toEqual([
      "collection.relation-parent",
      "collection.relation-subseries",
      "collection.relation-spin-off-series",
    ]);
  });

  it("collapses long lists and expands on toggle", async () => {
    const many = Array.from({ length: 10 }, (_, i) =>
      rel(`c${i}`, "subseries"),
    );
    const wrapper = mountRelations([], many);

    expect(wrapper.findAll(".r-coll-rel__link")).toHaveLength(6);
    expect(wrapper.get("button").text()).toBe(
      "collection.relations-show-more:4",
    );

    await wrapper.get("button").trigger("click");

    expect(wrapper.findAll(".r-coll-rel__link")).toHaveLength(10);
    expect(wrapper.get("button").text()).toBe("collection.relations-show-less");
  });

  it("shows no toggle for short lists", () => {
    const wrapper = mountRelations([], [rel("a", "subseries")]);

    expect(wrapper.find("button").exists()).toBe(false);
  });
});
