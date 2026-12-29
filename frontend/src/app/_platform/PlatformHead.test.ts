import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { platformFixture } from "@/app/utils/platform.fixtures";
import PlatformHead from "./PlatformHead.vue";

vi.mock("vue-i18n", () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock("@/app/composables/useNavTitle", () => ({
  useCollapsingTitle: vi.fn(),
}));
vi.mock("@/app/composables/usePlatformPlayable", () => ({
  playTooltip: () => "",
  usePlatformPlayable: () => ({ mode: null, emulator: null, streamLabel: "" }),
}));

function mountHead(description: string, tags: string[] = ["Console"]) {
  return mount(PlatformHead, {
    props: {
      platform: platformFixture(),
      tab: "library",
      tabs: [],
      tags,
      description,
      stats: [],
      providers: [],
      canEdit: false,
      canScan: false,
      canDownload: false,
      labels: {
        upload: "",
        scan: "",
        random: "",
        download: "",
        addPhysical: "",
      },
    },
    global: {
      stubs: {
        PlatformDescription: {
          props: { content: { type: String, default: "" } },
          template: "<p>{{ content }}</p>",
        },
        PlatformIcon: true,
        RButton: true,
        RChip: { template: "<span class='chip'><slot /></span>" },
        RTabNav: true,
      },
    },
  });
}

describe("PlatformHead description", () => {
  it("renders as a text block outside the chip row", () => {
    const wrapper = mountHead("First line\nSecond line");

    expect(wrapper.get(".info-panel__description").text()).toBe(
      "First line\nSecond line",
    );
    expect(wrapper.findAll(".chip").map((chip) => chip.text())).toEqual([
      "Console",
    ]);
  });

  it("renders without a chip row when there are no tags", () => {
    const wrapper = mountHead("A description", []);

    expect(wrapper.find(".info-panel__tags").exists()).toBe(false);
    expect(wrapper.find(".info-panel__description").exists()).toBe(true);
  });

  it("is omitted when empty", () => {
    expect(mountHead("").find(".info-panel__description").exists()).toBe(false);
  });
});
