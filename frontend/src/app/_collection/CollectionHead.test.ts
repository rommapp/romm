import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { collectionFixture } from "@/app/utils/collection.fixtures";
import CollectionHead from "./CollectionHead.vue";

vi.mock("vue-i18n", () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock("@/app/composables/useNavTitle", () => ({
  useCollapsingTitle: vi.fn(),
}));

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
