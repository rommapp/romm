import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import ProviderGrid from "./ProviderGrid.vue";

vi.mock("vue-i18n");

describe("ProviderGrid", () => {
  it("shows a linked TheGamesDB ID and the local source IDs", () => {
    const wrapper = mount(ProviderGrid, {
      props: {
        rom: detailedRomFixture({
          tgdb_id: 56105,
          gamelist_id: "gamelist-123",
          libretro_id: "0123456789abcdef0123456789abcdef01234567",
        }),
      },
    });

    const cards = wrapper.findAll(".provider-card");
    const tgdb = cards.find((card) => card.text().includes("TheGamesDB"));
    expect(tgdb?.text()).toContain("56105");
    expect(tgdb?.attributes("href")).toBe(
      "https://thegamesdb.net/game.php?id=56105",
    );
    for (const [name, id] of [
      ["ES-DE", "gamelist-123"],
      ["Libretro", "0123456789abcdef0123456789abcdef01234567"],
    ] as const) {
      const card = cards.find((entry) => entry.text().includes(name));
      expect(card?.text()).toContain(id);
      expect(card?.element.tagName).toBe("DIV");
    }
  });

  it("shows unmatched sources without links", () => {
    const wrapper = mount(ProviderGrid, {
      props: { rom: detailedRomFixture() },
    });

    for (const name of ["TheGamesDB", "ES-DE", "Libretro"]) {
      const card = wrapper
        .findAll(".provider-card")
        .find((entry) => entry.text().includes(name));
      expect(card?.text()).toContain("common.not-linked");
      expect(card?.element.tagName).toBe("DIV");
    }
  });
});
