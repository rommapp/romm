import { flushPromises, mount } from "@vue/test-utils";
import mitt, { type Emitter } from "mitt";
import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import type { SearchRom, SimpleRom } from "@/app/stores/roms";
import type { Events } from "@/app/types/emitter";
import { romFixture } from "@/app/utils/rom.fixtures";
import MatchRomDialog from "./MatchRomDialog.vue";

const { searchRom, updateRom } = vi.hoisted(() => ({
  searchRom: vi.fn(),
  updateRom: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRoute: () => ({ name: "gallery" }),
}));
vi.mock("@/app/services/api/rom", () => ({
  default: { searchRom, updateRom },
}));
vi.mock("@/app/stores/heartbeat", () => ({
  default: () => ({
    value: {
      METADATA_SOURCES: { IGDB_API_ENABLED: true, DEMOZOO_API_ENABLED: true },
    },
  }),
}));
vi.mock("@/app/stores/roms", () => ({ default: () => ({ currentRom: null }) }));
vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({ lgAndUp: ref(true) }),
}));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ applyRomWrite: vi.fn() }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error: vi.fn() }),
}));

const RDialog = {
  props: { modelValue: { type: Boolean, default: false } },
  emits: ["close"],
  template: `<div v-if="modelValue"><slot name="toolbar" /><slot name="content" /></div>`,
};
const RButton = {
  emits: ["click"],
  template: `<button type="button" @click="$emit('click')"><slot /></button>`,
};
const MatchRomBodyGrid = {
  props: { results: { type: Array, default: () => [] } },
  template: `<ul><li v-for="r in results" :key="r.name" class="match">{{ r.name }}</li></ul>`,
};

function rom(overrides: Partial<SimpleRom> = {}): SimpleRom {
  return romFixture({
    id: 1,
    name: "Blur",
    fs_name: "Blur.zip",
    fs_name_no_tags: "Blur",
    platform_id: 1,
    is_identified: true,
    ...overrides,
  });
}

function match(overrides: Partial<SearchRom> = {}): SearchRom {
  return {
    name: "Blur",
    igdb_id: 1,
    platform_id: 1,
    is_identified: true,
    is_unidentified: false,
    ...overrides,
  };
}

describe("MatchRomDialog", () => {
  it("drops a search left running when the dialog closes", async () => {
    let finishStale: (value: { data: SearchRom[] }) => void = () => {};
    searchRom
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishStale = resolve;
        }),
      )
      .mockResolvedValueOnce({ data: [match({ name: "Doom" })] });
    const emitter: Emitter<Events> = mitt<Events>();
    const wrapper = mount(MatchRomDialog, {
      global: {
        provide: { emitter },
        stubs: {
          RDialog,
          RButton,
          MatchRomBodyGrid,
          RTextField: true,
          RSelect: true,
          RSegmentedControl: true,
          RIcon: true,
          RSpinner: true,
          RTooltip: true,
        },
      },
    });
    const search = () =>
      wrapper
        .findAll("button")
        .find((b) => b.text() === "common.search")
        ?.trigger("click");

    emitter.emit("showMatchRomDialog", rom());
    await flushPromises();
    await search();
    wrapper.findComponent(RDialog).vm.$emit("close");

    emitter.emit(
      "showMatchRomDialog",
      rom({
        id: 2,
        name: "Doom",
        fs_name: "Doom.zip",
        fs_name_no_tags: "Doom",
      }),
    );
    await flushPromises();
    await search();
    await flushPromises();
    finishStale({ data: [match()] });
    await flushPromises();

    expect(wrapper.findAll("li.match").map((li) => li.text())).toEqual([
      "Doom",
    ]);
  });

  it("blurs the search input when a search starts", async () => {
    searchRom.mockResolvedValue({ data: [] });
    const emitter: Emitter<Events> = mitt<Events>();
    const wrapper = mount(MatchRomDialog, {
      attachTo: document.body,
      global: {
        provide: { emitter },
        stubs: {
          RDialog,
          RButton,
          MatchRomBodyGrid,
          RTextField: { template: "<input />" },
          RSelect: true,
          RSegmentedControl: true,
          RIcon: true,
          RSpinner: true,
          RTooltip: true,
        },
      },
    });

    emitter.emit("showMatchRomDialog", rom());
    await flushPromises();
    const input = wrapper.get(".r-match__search-row input")
      .element as HTMLInputElement;
    input.focus();
    expect(document.activeElement).toBe(input);

    await wrapper
      .findAll("button")
      .find((b) => b.text() === "common.search")
      ?.trigger("click");

    expect(document.activeElement).not.toBe(input);
    wrapper.unmount();
  });

  it("shows and applies a result only Demozoo matched", async () => {
    const demo = match({
      name: "Remix",
      igdb_id: null,
      demozoo_id: 88981,
      demozoo_url_cover: "https://media.demozoo.org/remix.png",
    });
    searchRom.mockResolvedValue({ data: [demo] });
    updateRom.mockResolvedValue({ data: rom() });
    const emitter: Emitter<Events> = mitt<Events>();
    const wrapper = mount(MatchRomDialog, {
      global: {
        provide: { emitter },
        stubs: {
          RDialog,
          RButton,
          MatchRomBodyGrid,
          RTextField: true,
          RSelect: true,
          RSegmentedControl: true,
          RIcon: true,
          RSpinner: true,
          RTooltip: true,
        },
      },
    });

    emitter.emit("showMatchRomDialog", rom());
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((b) => b.text() === "common.search")
      ?.trigger("click");
    await flushPromises();
    expect(wrapper.findAll("li.match").map((li) => li.text())).toEqual([
      "Remix",
    ]);

    const chip = wrapper.get('button:has(img[alt="Demozoo"])');
    await chip.trigger("click");
    expect(chip.attributes("aria-pressed")).toBe("false");
    expect(wrapper.findAll("li.match")).toHaveLength(0);
    await chip.trigger("click");
    expect(chip.attributes("aria-pressed")).toBe("true");
    expect(wrapper.findAll("li.match")).toHaveLength(1);

    wrapper
      .findComponent(MatchRomBodyGrid)
      .vm.$emit("confirm", { matchedRom: demo, renameFromSource: false });
    await flushPromises();
    expect(updateRom).toHaveBeenCalledWith({
      rom: expect.objectContaining({
        demozoo_id: 88981,
        url_cover: "https://media.demozoo.org/remix.png",
      }),
      rematch: true,
    });
  });
});
