import { describe, expect, it } from "vitest";
import type { SearchRom } from "@/app/stores/roms";
import { firstAvailableCover, getMatchSources } from "./types";

const demo: SearchRom = {
  name: "Remix",
  platform_id: 1,
  is_identified: true,
  is_unidentified: false,
  demozoo_id: 88981,
  igdb_url_cover: "",
  demozoo_url_cover: "https://media.demozoo.org/remix.png",
};

describe("MatchRom cover helpers", () => {
  it("offers the Demozoo cover as a source", () => {
    expect(getMatchSources(demo)).toEqual([
      expect.objectContaining({
        name: "Demozoo",
        url_cover: demo.demozoo_url_cover,
      }),
    ]);
  });

  it("uses the Demozoo cover for the result card", () => {
    expect(firstAvailableCover(demo)).toBe(demo.demozoo_url_cover);
  });
});
