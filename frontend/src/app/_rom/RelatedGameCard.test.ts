import { flushPromises, mount } from "@vue/test-utils";
import { AxiosHeaders, type AxiosResponse } from "axios";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RelatedGame } from "@/__generated__";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import RelatedGameCard, { type RelatedGameSource } from "./RelatedGameCard.vue";

const { push } = vi.hoisted(() => ({ push: vi.fn() }));

vi.mock("vue-i18n");
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/app/services/api/rom", () => ({
  default: { getRomByMetadataProvider: vi.fn() },
}));
vi.mock("@/lib", () => ({ RIcon: { template: "<i />" } }));
vi.mock("@/app/components/GameCard/GameCard.vue", () => ({
  default: {
    emits: ["click"],
    template: `<button data-test="card" @click="$emit('click', $event)"><slot name="overlay" /></button>`,
  },
}));

const lookup = vi.mocked(romApi.getRomByMetadataProvider);

function romResponse(rom: DetailedRom): AxiosResponse<DetailedRom> {
  return {
    data: rom,
    status: 200,
    statusText: "OK",
    headers: {},
    config: { headers: new AxiosHeaders() },
  };
}

const DLC: RelatedGame = {
  id: 1207664643,
  name: "Hearts of Stone",
  slug: "the_witcher_3_wild_hunt_hearts_of_stone",
  type: "dlc",
  cover_url: "https://images.gog-statics.com/hos.jpg",
};

async function mountCard(game: RelatedGame, source: RelatedGameSource) {
  const wrapper = mount(RelatedGameCard, { props: { game, source } });
  await flushPromises();
  return wrapper;
}

describe("RelatedGameCard with GOG games", () => {
  beforeEach(() => {
    vi.spyOn(window, "open").mockReturnValue(null);
    lookup.mockRejectedValue(new Error("not found"));
  });

  it("looks the game up by its GOG product ID", async () => {
    await mountCard(DLC, "gog");

    expect(lookup).toHaveBeenCalledWith({ field: "gog_id", id: DLC.id });
  });

  it("opens the GOG store page when the game isn't in the library", async () => {
    const wrapper = await mountCard(DLC, "gog");

    await wrapper.get('[data-test="card"]').trigger("click");

    expect(window.open).toHaveBeenCalledWith(
      "https://www.gog.com/en/game/the_witcher_3_wild_hunt_hearts_of_stone",
      "_blank",
      "noopener,noreferrer",
    );
  });

  it("searches the GOG store for a game without a store page", async () => {
    const wrapper = await mountCard({ ...DLC, slug: "" }, "gog");

    await wrapper.get('[data-test="card"]').trigger("click");

    expect(window.open).toHaveBeenCalledWith(
      "https://www.gog.com/en/games?query=Hearts%20of%20Stone",
      "_blank",
      "noopener,noreferrer",
    );
  });

  it("opens the local ROM when the library has the game", async () => {
    lookup.mockResolvedValue(romResponse(detailedRomFixture({ id: 42 })));
    const wrapper = await mountCard(DLC, "gog");

    await wrapper.get('[data-test="card"]').trigger("click");

    expect(push).toHaveBeenCalledWith("/rom/42");
    expect(window.open).not.toHaveBeenCalled();
  });
});

describe("RelatedGameCard external tag", () => {
  it.each([
    { source: "igdb", provider: "IGDB" },
    { source: "gog", provider: "GOG" },
  ] as const)(
    "describes a card that opens $provider",
    async ({ source, provider }) => {
      lookup.mockRejectedValue(new Error("not found"));
      const wrapper = await mountCard(DLC, source);

      const tag = wrapper.get('[role="img"]');
      expect(tag.text()).toBe(provider);
      expect(tag.attributes("aria-label")).toBe(
        `common.open-item:{"name":"${provider}"}`,
      );
      expect(
        wrapper.get('[data-test="card"]').attributes("aria-describedby"),
      ).toBe(tag.attributes("id"));
    },
  );

  it("never shows on a game that resolves to the library", async () => {
    let resolveLookup!: (response: AxiosResponse<DetailedRom>) => void;
    lookup.mockReturnValue(
      new Promise((resolve) => {
        resolveLookup = resolve;
      }),
    );
    const wrapper = await mountCard(DLC, "gog");
    expect(wrapper.find('[role="img"]').exists()).toBe(false);

    resolveLookup(romResponse(detailedRomFixture({ id: 42 })));
    await flushPromises();

    expect(wrapper.text()).toContain("common.owned");
    expect(wrapper.find('[role="img"]').exists()).toBe(false);
    expect(
      wrapper.get('[data-test="card"]').attributes("aria-describedby"),
    ).toBeUndefined();
  });
});
