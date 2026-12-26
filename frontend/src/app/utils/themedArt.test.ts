import { afterEach, describe, expect, it } from "vitest";
import { getMissingCoverImage } from "@/app/utils/covers";
import { applyThemeAccent } from "@/app/utils/themePalette";
import { themedArt } from "@/app/utils/themedArt";
import { themeAccents } from "@/lib/tokens";

const PURPLES = /#(553e98|553f99|371f69|38286a|bda5cf|bea4e1|ede4f1|ede5f8)/i;
const PEACHES = /#(ff9b85|e1a38e|e5c7a7)/i;

afterEach(() => applyThemeAccent(""));

describe("themedArt", () => {
  it("serves the bundled files for the default palette", () => {
    for (const url of Object.values(themedArt.value)) {
      expect(url).toMatch(/^\/assets\/.+\.svg$/);
    }
  });

  it("recolors every purple and keeps the peach", () => {
    applyThemeAccent(themeAccents.teal);
    const { avatar, wordmark, ...withPeach } = themedArt.value;
    for (const url of [avatar, wordmark, ...Object.values(withPeach)]) {
      expect(url).toMatch(/^data:image\/svg\+xml,/);
      expect(decodeURIComponent(url)).not.toMatch(PURPLES);
    }
    for (const url of Object.values(withPeach)) {
      expect(decodeURIComponent(url)).toMatch(PEACHES);
    }
  });

  it("recolors generated covers and restores them", () => {
    const original = getMissingCoverImage("Tetris");
    applyThemeAccent(themeAccents.teal);
    expect(decodeURIComponent(getMissingCoverImage("Tetris"))).not.toMatch(
      PURPLES,
    );
    applyThemeAccent("");
    expect(getMissingCoverImage("Tetris")).toBe(original);
  });
});
