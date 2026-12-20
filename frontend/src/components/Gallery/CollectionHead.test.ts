import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type {
  CollectionSchema,
  VirtualCollectionSchema,
} from "@/__generated__";
import {
  collectionFixture,
  virtualCollectionFixture,
} from "@/utils/collection.fixtures";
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
  const child = {
    id: "x",
    name: "Child",
    relation_type: "subseries" as const,
    rom_count: 3,
  };

  function mountHead(
    collection: CollectionSchema | VirtualCollectionSchema,
    kind: "virtual" | "regular",
  ) {
    return mount(CollectionHead, {
      props: {
        collection,
        kind,
        kindLabel: "Collection",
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

  const hasRelations = (wrapper: ReturnType<typeof mountHead>) =>
    wrapper.findComponent({ name: "CollectionRelations" }).exists();

  it("shows relations on a virtual collection that has them", () => {
    const collection = virtualCollectionFixture({ children: [child] });

    expect(hasRelations(mountHead(collection, "virtual"))).toBe(true);
  });

  it("shows none on a virtual collection without relations", () => {
    expect(hasRelations(mountHead(virtualCollectionFixture(), "virtual"))).toBe(
      false,
    );
  });

  it("shows none on a regular collection", () => {
    expect(hasRelations(mountHead(collectionFixture(), "regular"))).toBe(false);
  });
});
