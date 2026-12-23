import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { colorBrand, colorDark, colorLight, themeAccents } from "@/tokens";
import {
  applyThemeAccent,
  buildBrandPalette,
  buildThemeVariables,
  contrast,
} from "@/utils/themePalette";

const hex = (n: number) => `#${n.toString(16).padStart(6, "0")}`;
// Steps every channel through 0x00..0xff in 0x33 increments.
const SWEEP = Array.from({ length: 216 }, (_, i) =>
  hex(
    ((Math.floor(i / 36) * 0x33) << 16) |
      (((Math.floor(i / 6) % 6) * 0x33) << 8) |
      ((i % 6) * 0x33),
  ),
);

function mix(fg: string, bg: string, amount: number): string {
  const channel = (value: string, i: number) =>
    parseInt(value.slice(1 + i * 2, 3 + i * 2), 16);
  return `#${[0, 1, 2]
    .map((i) =>
      Math.round(channel(fg, i) * amount + channel(bg, i) * (1 - amount))
        .toString(16)
        .padStart(2, "0"),
    )
    .join("")}`;
}

const style = document.documentElement.style;
afterEach(() => applyThemeAccent(""));

describe("buildBrandPalette", () => {
  it.each([...Object.values(themeAccents), ...SWEEP])(
    "keeps %s readable in both schemes",
    (accent) => {
      const { dark, light } = buildBrandPalette(accent);
      for (const [palette, bg] of [
        [dark, colorDark.bg],
        [light, colorLight.bg],
      ] as const) {
        const wash = mix(palette.primary, bg, 0.14);
        expect(contrast(palette.primary, wash)).toBeGreaterThanOrEqual(4.5);
        expect(contrast(palette.secondary, bg)).toBeGreaterThanOrEqual(4.5);
        expect(
          contrast(colorBrand.onPrimary, palette.solid),
        ).toBeGreaterThanOrEqual(4.5);
        expect(
          contrast(colorBrand.onPrimary, palette.pressed),
        ).toBeGreaterThanOrEqual(4.5);
        expect(palette.hover).not.toBe(palette.primary);
      }
    },
  );
});

describe("applyThemeAccent", () => {
  it("only overrides tokens that exist", () => {
    const css = readFileSync(resolve("src/styles/tokens.css"), "utf-8");
    for (const name of Object.keys(buildThemeVariables(themeAccents.blue))) {
      expect(css).toContain(`${name}:`);
    }
  });

  it("sets the overrides and clears them for the default", () => {
    applyThemeAccent(themeAccents.teal);
    expect(style.getPropertyValue("--r-color-brand-primary")).not.toBe("");
    applyThemeAccent("");
    expect(style.length).toBe(0);
  });

  it.each(["red", "#fff", "#12345g", "url(https://example.com)", null, 7])(
    "treats %s as the default",
    (value) => {
      applyThemeAccent(themeAccents.teal);
      applyThemeAccent(value);
      expect(style.length).toBe(0);
    },
  );
});
