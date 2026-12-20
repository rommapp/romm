import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { collectionFixture } from "@/utils/collection.fixtures";
import CollectionHead from "./CollectionHead.vue";

vi.mock("vue-i18n", () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock("@/composables/useNavTitle", () => ({ useCollapsingTitle: vi.fn() }));

function mountHead(description: string) {
  return mount(CollectionHead, {
    props: {
      collection: collectionFixture(),
      kind: "regular",
      kindLabel: "Collection",
      description,
      covers: [],
      tab: "library",
      tabs: [],
      canDownload: false,
    },
    global: {
      stubs: { CollectionMosaic: true, RButton: true, RTabNav: true },
    },
  });
}

describe("CollectionHead description", () => {
  it("renders as a text block outside the chip row", () => {
    const wrapper = mountHead("First line\nSecond line");

    expect(wrapper.get(".info-panel__description").text()).toBe(
      "First line\nSecond line",
    );
    expect(wrapper.find(".info-panel__tags").exists()).toBe(false);
  });

  it("is omitted when empty", () => {
    expect(mountHead("").find(".info-panel__description").exists()).toBe(false);
  });
});

describe("CollectionHead relations", () => {
  const relation = {
    id: "x",
    name: "Child",
    relation_type: "subseries" as const,
    rom_count: 3,
  };

  function mountVirtual(kind: "virtual" | "regular") {
    return mount(CollectionHead, {
      props: {
        collection: { ...collectionFixture(), children: [relation] } as never,
        kind,
        kindLabel: "Virtual",
        description: "",
        covers: [],
        tab: "library",
        tabs: [],
        canDownload: false,
      },
      global: {
        stubs: {
          CollectionMosaic: true,
          RButton: true,
          RTabNav: true,
          CollectionRelations: true,
        },
      },
    });
  }

  const relations = (kind: "virtual" | "regular") =>
    mountVirtual(kind).findComponent({ name: "CollectionRelations" });

  it("shows relations on a virtual collection", () => {
    expect(relations("virtual").exists()).toBe(true);
  });

  it("ignores relations on other kinds", () => {
    expect(relations("regular").exists()).toBe(false);
  });
});
