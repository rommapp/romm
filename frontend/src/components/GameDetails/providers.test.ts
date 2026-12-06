import { describe, expect, it } from "vitest";
import { detailedRomFixture } from "@/utils/rom.fixtures";
import { PROVIDERS } from "./providers";

const gog = PROVIDERS.find((provider) => provider.key === "gog_id")!;

describe("GOG provider link", () => {
  it("opens the store page the match recorded", () => {
    const rom = detailedRomFixture({
      gog_id: 1207658934,
      gog_metadata: {
        store_url: "https://www.gog.com/en/game/dungeon_keeper_2",
      },
    });

    expect(gog.url?.(1207658934, rom)).toBe(
      "https://www.gog.com/en/game/dungeon_keeper_2",
    );
  });

  it("searches the store by title without a recorded store page", () => {
    const rom = detailedRomFixture({
      name: "Dungeon Keeper 2",
      gog_id: 1207658934,
      gog_metadata: {},
    });

    expect(gog.url?.(1207658934, rom)).toBe(
      "https://www.gog.com/en/games?query=Dungeon%20Keeper%202",
    );
  });

  it.each(["javascript:alert(1)", "https://evil.example/gog.com/", ""])(
    "searches the store instead of linking %j",
    (storeUrl) => {
      const rom = detailedRomFixture({
        name: "Dungeon Keeper 2",
        gog_id: 1207658934,
        gog_metadata: { store_url: storeUrl },
      });

      expect(gog.url?.(1207658934, rom)).toBe(
        "https://www.gog.com/en/games?query=Dungeon%20Keeper%202",
      );
    },
  );
});
