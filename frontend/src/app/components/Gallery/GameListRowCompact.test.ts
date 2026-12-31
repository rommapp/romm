import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import storeGalleryRoms from "@/app/stores/galleryRoms";
import storeGallerySelection from "@/app/stores/gallerySelection";
import GameListRow from "./GameListRow.vue";
import { ROM_USER, rom, SIBLING } from "./listRowFixture";

vi.mock("vue-i18n");

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRouter: () => ({ push: vi.fn() }),
}));

const smAndDown = ref(true);
vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({ smAndDown }),
}));

function mountRow(props: Record<string, unknown> = {}) {
  return mount(GameListRow, {
    props: { rom: rom(), ...props },
    global: {
      stubs: {
        GameActionButton: true,
        GameCard: true,
        RCheckbox: true,
        RChip: true,
        RIcon: true,
        PlatformIcon: true,
        RTooltip: true,
        SiblingBadge: true,
      },
    },
  });
}

/** The facts line's text pieces, separators included. */
function facts(wrapper: ReturnType<typeof mountRow>): string[] {
  return wrapper
    .findAll(".r-list-compact__facts > span")
    .map((el) => el.text());
}

describe("list row on phones and tablets", () => {
  beforeEach(() => {
    smAndDown.value = true;
  });

  it("trades the columns for a title and a facts line", () => {
    const wrapper = mountRow();

    expect(wrapper.find(".game-list-row__compact").exists()).toBe(true);
    expect(wrapper.find(".game-list-row__cell").exists()).toBe(false);
    expect(facts(wrapper)).toEqual(["Super Nintendo", "·", "1995"]);
  });

  it("leaves the platform out where the whole list shares one", () => {
    const wrapper = mountRow({ showPlatformColumn: false });

    expect(facts(wrapper)).toEqual(["1995"]);
  });

  it("keeps the columns on wider viewports", () => {
    smAndDown.value = false;

    const wrapper = mountRow();

    expect(wrapper.find(".game-list-row__compact").exists()).toBe(false);
    expect(wrapper.find(".game-list-row__cell").exists()).toBe(true);
  });

  it("asks the parent to open its detail panel", async () => {
    const wrapper = mountRow({ expandable: true });

    await wrapper.get(".game-list-row__chevron").trigger("click");

    expect(wrapper.emitted("toggle-expand")).toHaveLength(1);
  });

  it("offers no chevron where the row cannot grow", () => {
    const wrapper = mountRow();

    expect(wrapper.find(".game-list-row__chevron").exists()).toBe(false);
  });

  it("moves the remaining columns into the open panel", () => {
    const wrapper = mountRow({ expandable: true, expanded: true });

    const fields = wrapper
      .findAll(".game-list-row__field-value")
      .map((el) => el.text());
    // The file name, plus what the facts line leaves out.
    expect(fields).toContain("Chrono Trigger.sfc");
    expect(fields).toContain("4 MB");
    expect(fields).toContain("9.1");
    expect(fields).toContain("USA");
    expect(fields).toContain("en");
  });

  it("shows playtime in the open panel", () => {
    const wrapper = mountRow({
      rom: rom({ rom_user: { ...ROM_USER, play_time_ms: 7_200_000 } }),
      expandable: true,
      expanded: true,
    });

    const fields = wrapper
      .findAll(".game-list-row__field-value")
      .map((el) => el.text());
    expect(fields).toContain("2h");
  });

  it("marks an unplayed game like any other empty value", () => {
    const wrapper = mountRow({ expandable: true, expanded: true });

    const fields = wrapper
      .findAll(".game-list-row__field-value")
      .map((el) => el.text());
    expect(fields).not.toContain("-");
    expect(fields.at(-1)).toBe("—");
  });
});

describe("list row selection", () => {
  beforeEach(() => {
    smAndDown.value = false;
  });

  // Seeded after mounting: the first gallery row to mount resets the store.
  async function mountGalleryRow(attrs: Record<string, unknown> = {}) {
    const wrapper = mountRow({ rom: undefined, position: 0, ...attrs });
    storeGalleryRoms().byPosition.set(0, rom());
    await flushPromises();
    return wrapper;
  }

  it("selects on Space from its name link", async () => {
    const wrapper = await mountGalleryRow();

    await wrapper.get("a.game-list-row__name").trigger("keydown", { key: " " });

    expect(storeGallerySelection().ids).toEqual([rom().id]);
    expect(wrapper.get("[role=row]").attributes("aria-selected")).toBe("true");
  });

  it("is a row with one cell on phones", async () => {
    smAndDown.value = true;
    const row = (await mountGalleryRow()).get("[role=row]");

    expect(
      Array.from(row.element.children).map((c) => c.getAttribute("role")),
    ).toEqual(["gridcell"]);
  });
  it("is a grid row of cells, with the name as its link", async () => {
    const wrapper = await mountGalleryRow({ "aria-rowindex": 4 });
    const row = wrapper.get("[role=row]");

    expect(row.attributes("aria-rowindex")).toBe("4");
    expect(row.attributes("aria-selected")).toBe("false");
    expect(
      row.element.children.length,
      "every column is a cell",
    ).toBeGreaterThan(1);
    for (const child of Array.from(row.element.children)) {
      expect(child.getAttribute("role")).toBe("gridcell");
    }
    expect(row.get("a.game-list-row__name").attributes("href")).toBe(
      `/rom/${rom().id}`,
    );
  });
});

describe("list row playtime", () => {
  const HOUR_MS = 3_600_000;
  const played = {
    fs_name_no_ext: "Game (Korea)",
    rom_user: { ...ROM_USER, play_time_ms: HOUR_MS },
    group_play_time_ms: 11 * HOUR_MS,
    sibling_roms: [
      {
        ...SIBLING,
        fs_name_no_ext: "Game (Korea) (Rev 2)",
        play_time_ms: 9 * HOUR_MS,
      },
    ],
  };
  const ungrouped = { ...played, group_play_time_ms: null };

  beforeEach(() => {
    smAndDown.value = false;
  });

  async function mountPlayed(gallery: boolean) {
    const wrapper = mount(GameListRow, {
      props: gallery ? { position: 0 } : { rom: rom(ungrouped) },
      global: {
        stubs: {
          GameActionButton: true,
          GameCard: true,
          PlatformIcon: true,
          SiblingBadge: true,
          RTooltip: { template: "<div class='tip'><slot /></div>" },
        },
      },
    });
    if (gallery) storeGalleryRoms().byPosition.set(0, rom(played));
    await flushPromises();
    return wrapper;
  }

  it("shows the server's total for a grouped game and lists each version", async () => {
    const wrapper = await mountPlayed(true);

    const cell = wrapper
      .get(".playtime-breakdown")
      .element.closest("[role='gridcell']");
    expect(cell?.textContent?.trim()).toMatch(/^11h/);
    expect(
      wrapper.findAll(".playtime-breakdown span").map((el) => el.text()),
    ).toEqual(["Game (Korea)", "1h", "Game (Korea) (Rev 2)", "9h"]);
  });

  it("lists each version after a tap on the phone panel's playtime", async () => {
    smAndDown.value = true;
    const wrapper = mount(GameListRow, {
      attachTo: document.body,
      props: { position: 0, expandable: true, expanded: true },
      global: {
        stubs: {
          GameActionButton: true,
          GameCard: true,
          PlatformIcon: true,
          SiblingBadge: true,
        },
      },
    });
    storeGalleryRoms().byPosition.set(0, rom(played));
    await flushPromises();

    const value = wrapper.get("button.game-list-row__playtime");
    expect(value.text()).toBe("11h");
    await value.trigger("pointerdown", { pointerType: "touch" });
    await value.trigger("click");
    await flushPromises();

    expect(
      Array.from(
        document.body.querySelectorAll(".playtime-breakdown span"),
        (el) => el.textContent?.trim(),
      ),
    ).toEqual(["Game (Korea)", "1h", "Game (Korea) (Rev 2)", "9h"]);
    wrapper.unmount();
  });

  it("shows one version's playtime where games aren't grouped", async () => {
    const wrapper = await mountPlayed(false);

    expect(wrapper.find(".playtime-breakdown").exists()).toBe(false);
    expect(wrapper.text()).toContain("1h");
    expect(wrapper.text()).not.toContain("10h");
  });
});
