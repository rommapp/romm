import { flushPromises, mount } from "@vue/test-utils";
import mitt, { type Emitter } from "mitt";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  CoverResource,
  SearchCoverSchema,
  SearchRomSchema,
} from "@/__generated__";
import type { Events } from "@/app/types/emitter";
import { romFixture } from "@/app/utils/rom.fixtures";
import SearchCoverDialog from "./SearchCoverDialog.vue";

const { searchCover, searchRom, heartbeat } = vi.hoisted(() => ({
  searchCover: vi.fn(),
  searchRom: vi.fn(),
  heartbeat: {
    value: {
      METADATA_SOURCES: {
        STEAMGRIDDB_API_ENABLED: true,
        STEAM_API_ENABLED: true,
      } as Record<string, boolean>,
    },
  },
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/sgdb", () => ({ default: { searchCover } }));
vi.mock("@/app/services/api/rom", () => ({ default: { searchRom } }));
vi.mock("@/app/stores/heartbeat", () => ({ default: () => heartbeat }));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: vi.fn() }),
}));

const RDialog = {
  props: { modelValue: { type: Boolean, default: false } },
  template: `<div v-if="modelValue"><slot name="header" /><slot name="toolbar" /><slot name="content" /></div>`,
};
const RCollapsible = {
  props: { title: { type: String, default: "" } },
  template: `<section class="group" :data-title="title"><slot /></section>`,
};
const RMenu = {
  template: `<div><slot name="activator" :props="{}" /><slot /></div>`,
};
const RMenuItem = {
  props: { label: { type: String, default: "" } },
  emits: ["click"],
  template: `<button type="button" class="menu-item" @click="$emit('click')">{{ label }}</button>`,
};

function resource(url: string, score = 0): CoverResource {
  return {
    thumb: url,
    url,
    type: "static",
    width: 600,
    height: 900,
    style: "",
    author: "",
    score,
    nsfw: false,
    humor: false,
    epilepsy: false,
  };
}

function cover(
  provider: SearchCoverSchema["provider"],
  url: string,
): SearchCoverSchema {
  return { provider, name: "Blur", resources: [resource(url)] };
}

const rom = romFixture({
  id: 5,
  platform_id: 2,
  name: "Blur",
  steam_id: 49800,
});

async function openDialog(withRom = false) {
  const emitter: Emitter<Events> = mitt<Events>();
  const picked = vi.fn();
  emitter.on("updateUrlCover", picked);
  const wrapper = mount(SearchCoverDialog, {
    global: {
      provide: { emitter },
      stubs: {
        RDialog,
        RCollapsible,
        RMenu,
        RMenuItem,
        RTextField: true,
        RSelect: true,
        RSwitch: true,
        RButton: true,
        RIcon: true,
        RSpinner: true,
        REmptyState: true,
        RTooltip: true,
      },
    },
  });
  emitter.emit("showSearchCoverDialog", {
    term: "Blur",
    rom: withRom ? rom : undefined,
  });
  await flushPromises();
  return { wrapper, picked, emitter };
}

function gridGroups(
  wrapper: Awaited<ReturnType<typeof openDialog>>["wrapper"],
) {
  return wrapper
    .findAll("section.group")
    .map((g) => g.attributes("data-title"));
}

function gridThumbs(
  wrapper: Awaited<ReturnType<typeof openDialog>>["wrapper"],
) {
  return wrapper
    .findAll("section.group .r-sgdb__cover-img")
    .map((img) => img.attributes("src"));
}

describe("SearchCoverDialog", () => {
  beforeEach(() => {
    searchRom.mockResolvedValue({ data: [] });
  });

  it("toggling a provider chip hides its grid and brings it back", async () => {
    searchCover.mockResolvedValue({
      data: [
        cover("sgdb", "https://sgdb/thumb/a.png"),
        cover("steam", "https://steam/a.jpg"),
      ],
    });
    const { wrapper } = await openDialog();

    expect(gridGroups(wrapper)).toEqual(["Blur", "Blur"]);

    const steamChip = wrapper.find("button[aria-pressed]:nth-of-type(2)");
    await steamChip.trigger("click");
    expect(wrapper.findAll("section.group")).toHaveLength(1);

    await steamChip.trigger("click");
    expect(wrapper.findAll("section.group")).toHaveLength(2);
  });

  it("hands a Steam cover off untouched and swaps SteamGridDB thumbs to grids", async () => {
    searchCover.mockResolvedValue({
      data: [
        cover("sgdb", "https://sgdb/thumb/a.png"),
        cover("steam", "https://steam/thumb.jpg"),
      ],
    });
    const { wrapper, picked } = await openDialog();
    const tiles = wrapper.findAll("section.group button");

    await tiles[0]!.trigger("click");
    expect(picked).toHaveBeenLastCalledWith("https://sgdb/grid/a.png");

    // The dialog closes on pick, so reopen for the second tile.
    const second = await openDialog();
    await second.wrapper.findAll("section.group button")[1]!.trigger("click");
    expect(second.picked).toHaveBeenLastCalledWith("https://steam/thumb.jpg");
  });

  it("re-sorts the grid by votes from the sort menu", async () => {
    searchCover.mockResolvedValue({
      data: [
        {
          provider: "sgdb",
          name: "Blur",
          resources: [
            resource("https://sgdb/thumb/a.png", 1),
            resource("https://sgdb/thumb/b.png", 5),
          ],
        },
      ],
    });
    const { wrapper } = await openDialog();

    expect(gridThumbs(wrapper)).toEqual([
      "https://sgdb/thumb/a.png",
      "https://sgdb/thumb/b.png",
    ]);

    const byVotes = wrapper
      .findAll("button.menu-item")
      .find((item) => item.text() === "rom.cover-sort-votes");
    if (!byVotes) throw new Error("votes sort item not rendered");
    await byVotes.trigger("click");
    expect(gridThumbs(wrapper)).toEqual([
      "https://sgdb/thumb/b.png",
      "https://sgdb/thumb/a.png",
    ]);
  });

  it("searches again on reopen and drops the search left running on close", async () => {
    let finishStale: (value: { data: SearchCoverSchema[] }) => void = () => {};
    searchCover
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishStale = resolve;
        }),
      )
      .mockResolvedValueOnce({
        data: [cover("steam", "https://steam/doom.jpg")],
      });
    const { wrapper, emitter } = await openDialog();

    wrapper.findComponent(RDialog).vm.$emit("close");
    emitter.emit("showSearchCoverDialog", { term: "Doom" });
    await flushPromises();
    finishStale({ data: [cover("sgdb", "https://sgdb/thumb/blur.png")] });
    await flushPromises();

    expect(searchCover).toHaveBeenLastCalledWith({ searchTerm: "Doom" });
    expect(gridThumbs(wrapper)).toEqual(["https://steam/doom.jpg"]);
  });

  it("keeps a provider's match cover in the row when its grid came back empty", async () => {
    searchCover.mockResolvedValue({
      data: [cover("sgdb", "https://sgdb/thumb/a.png")],
    });
    searchRom.mockResolvedValue({
      data: [
        {
          steam_id: 49800,
          steam_url_cover: "https://steam/capsule.jpg",
          sgdb_url_cover: "https://sgdb/grid/b.png",
          igdb_url_cover: "https://igdb/c.jpg",
          name: "Blur",
          platform_id: 2,
          is_identified: true,
          is_unidentified: false,
        } satisfies SearchRomSchema,
      ],
    });
    const { wrapper } = await openDialog(true);

    const rowTitles = wrapper
      .findAll("button[title]")
      .map((b) => b.attributes("title"));
    expect(rowTitles).toEqual(["IGDB", "Steam"]);
  });

  describe("with IFDB as the only cover source", () => {
    const sources = heartbeat.value.METADATA_SOURCES;

    beforeEach(() => {
      heartbeat.value.METADATA_SOURCES = { IFDB_API_ENABLED: true };
      searchCover.mockClear();
    });
    afterEach(() => {
      heartbeat.value.METADATA_SOURCES = sources;
    });

    it("skips the grid search and offers the matched game's cover", async () => {
      const match = (ifdb_id: string): SearchRomSchema => ({
        ifdb_id,
        ifdb_url_cover: `https://ifdb.org/coverart?id=${ifdb_id}`,
        name: ifdb_id,
        platform_id: 2,
        is_identified: true,
        is_unidentified: false,
      });
      searchRom.mockResolvedValue({ data: [match("zork2"), match("zork1")] });
      const { wrapper, picked, emitter } = await openDialog();
      searchCover.mockClear();

      emitter.emit("showSearchCoverDialog", {
        term: "Zork",
        rom: romFixture({ id: 6, platform_id: 2, ifdb_id: "zork1" }),
      });
      await flushPromises();

      expect(searchCover).not.toHaveBeenCalled();
      await wrapper.find('button[title="IFDB"]').trigger("click");
      expect(picked).toHaveBeenLastCalledWith(
        "https://ifdb.org/coverart?id=zork1",
      );
    });
  });
});
