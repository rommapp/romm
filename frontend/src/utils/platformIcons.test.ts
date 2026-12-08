import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const ICON_DIR = join(
  dirname(fileURLToPath(import.meta.url)),
  "../../assets/platforms",
);

const svgs = readdirSync(ICON_DIR).filter((file) => file.endsWith(".svg"));

// Tiles size icons by width, so a canvas taller than it is wide spills out of
// the card. Centre the artwork on a square canvas instead of cropping to it.
describe("shipped platform SVGs", () => {
  it.each(svgs)("%s has a square viewBox at the origin", (file) => {
    const svg = readFileSync(join(ICON_DIR, file), "utf-8");
    const viewBox = /<svg\b[^>]*\bviewBox="([^"]+)"/.exec(svg)?.[1];
    expect(viewBox, "missing viewBox on the root <svg>").toBeDefined();
    const [x, y, width, height] = viewBox!
      .trim()
      .split(/[\s,]+/)
      .map(Number);
    expect({ x, y }).toEqual({ x: 0, y: 0 });
    expect(width).toBe(height);
  });
});
