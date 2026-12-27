import { shallowRef } from "vue";
import { colorBrand, colorDark, colorLight } from "@/app/tokens";

type Rgb = [r: number, g: number, b: number];
interface Hsl {
  h: number;
  s: number;
  l: number;
}

const HEX = /^#[0-9a-f]{6}$/i;

const MIN_CONTRAST = 4.5;
// Accent text also sits on accent-tinted backgrounds, which lower its contrast.
const TEXT_CONTRAST = 6;

// Surfaces that carry a faint brand tint and so follow the accent's hue.
const TINTED_SURFACES = {
  "--r-color-bg": "bg",
  "--r-color-panel": "panel",
  "--r-color-tooltip-bg": "tooltipBg",
  "--r-color-toast-bg": "toastBg",
  "--r-color-auth-glass": "authGlass",
  "--r-color-cover-placeholder": "coverPlaceholder",
  "--r-color-cover-placeholder-bright": "coverPlaceholderBright",
} as const satisfies Record<string, keyof typeof colorDark>;

export function isAccentColor(value: unknown): value is string {
  return typeof value === "string" && HEX.test(value);
}

function parseColor(value: string): { rgb: Rgb; alpha: number } {
  if (HEX.test(value)) {
    const n = parseInt(value.slice(1), 16);
    return { rgb: [n >> 16, (n >> 8) & 255, n & 255], alpha: 1 };
  }
  const [r = 0, g = 0, b = 0, alpha = 1] = (value.match(/[\d.]+/g) ?? []).map(
    Number,
  );
  return { rgb: [r, g, b], alpha };
}

function toHsl(rgb: Rgb): Hsl {
  const [r, g, b] = rgb.map((c) => c / 255) as Rgb;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const d = max - min;
  const l = (max + min) / 2;
  if (d === 0) return { h: 0, s: 0, l };
  let h: number;
  if (max === r) h = ((g - b) / d + 6) % 6;
  else if (max === g) h = (b - r) / d + 2;
  else h = (r - g) / d + 4;
  return { h: h * 60, s: d / (1 - Math.abs(2 * l - 1)), l };
}

function toRgb({ h, s, l }: Hsl): Rgb {
  const a = s * Math.min(l, 1 - l);
  const channel = (n: number) => {
    const k = (n + h / 30) % 12;
    return Math.round(255 * (l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))));
  };
  return [channel(0), channel(8), channel(4)];
}

function toHex(color: Hsl): string {
  return `#${toRgb(color)
    .map((c) => c.toString(16).padStart(2, "0"))
    .join("")}`;
}

function luminance([r, g, b]: Rgb): number {
  const linear = (c: number) => {
    const v = c / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrastRgb(a: Rgb, b: Rgb): number {
  const [la, lb] = [luminance(a), luminance(b)];
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** WCAG contrast ratio between two opaque colors. */
export function contrast(a: string, b: string): number {
  return contrastRgb(parseColor(a).rgb, parseColor(b).rgb);
}

function shiftLightness(color: Hsl, by: number): Hsl {
  return { ...color, l: Math.min(1, Math.max(0, color.l + by)) };
}

/** Moves lightness by `step` until `color` has `target` contrast with `against`. */
function reachContrast(
  color: Hsl,
  against: Rgb,
  target: number,
  step: number,
): Hsl {
  let out = color;
  while (contrastRgb(toRgb(out), against) < target && out.l > 0 && out.l < 1) {
    out = shiftLightness(out, step);
  }
  return out;
}

/** The brand tokens for each scheme, derived from one accent color. */
export function buildBrandPalette(accent: string) {
  const seed = toHsl(parseColor(accent).rgb);
  const darkPanel = parseColor(colorDark.panel).rgb;
  const lightPanel = parseColor(colorLight.panel).rgb;
  const onPrimary = parseColor(colorBrand.onPrimary).rgb;
  const lighten = (c: Hsl) => reachContrast(c, darkPanel, TEXT_CONTRAST, 0.01);
  const darken = (c: Hsl) => reachContrast(c, lightPanel, TEXT_CONTRAST, -0.01);

  // Clamp near-black and near-white accents so hover still differs from primary.
  const base = { ...seed, l: Math.min(0.85, Math.max(0.2, seed.l)) };
  const dark = lighten(base);
  const light = darken(base);
  const darkSolid = reachContrast(base, onPrimary, MIN_CONTRAST, -0.01);
  const muted = { ...base, s: base.s * 0.65 };

  return {
    dark: {
      primary: toHex(dark),
      hover: toHex(shiftLightness(dark, 0.1)),
      // A fill under white text, so it darkens the solid rather than `primary`.
      pressed: toHex(shiftLightness(darkSolid, -0.08)),
      solid: toHex(darkSolid),
      secondary: toHex(lighten(muted)),
    },
    light: {
      primary: toHex(light),
      hover: toHex(shiftLightness(light, -0.07)),
      pressed: toHex(shiftLightness(light, -0.12)),
      solid: toHex(light),
      secondary: toHex(darken(muted)),
    },
  };
}

const BRAND_SATURATION = toHsl(parseColor(colorBrand.primary).rgb).s;

function tint(token: string, accent: Hsl): string {
  const { rgb, alpha } = parseColor(token);
  const surface = toHsl(rgb);
  const [r, g, b] = toRgb({
    ...surface,
    h: accent.h,
    s: surface.s * Math.min(1, accent.s / BRAND_SATURATION),
  });
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/** Every CSS variable an accent overrides, with its value. */
export function buildThemeVariables(accent: string): Record<string, string> {
  const { dark, light } = buildBrandPalette(accent);
  const seed = toHsl(parseColor(accent).rgb);
  const pair = (key: keyof typeof dark) =>
    `light-dark(${light[key]}, ${dark[key]})`;

  return {
    "--r-color-brand-primary": pair("primary"),
    "--r-color-brand-primary-hover": pair("hover"),
    "--r-color-brand-primary-pressed": pair("pressed"),
    "--r-color-brand-primary-solid": pair("solid"),
    "--r-color-brand-secondary": pair("secondary"),
    "--r-color-avatar-gradient": `linear-gradient(135deg, ${dark.hover}, ${dark.pressed})`,
    ...Object.fromEntries(
      Object.entries(TINTED_SURFACES).map(([name, key]) => [
        name,
        `light-dark(${tint(colorLight[key], seed)}, ${tint(colorDark[key], seed)})`,
      ]),
    ),
  };
}

/** The accent on screen, a preview included. Empty for the default palette. */
export const activeAccent = shallowRef("");

/** Moves a brand color to the active accent's hue; as is for the default. */
export function themeColor(color: string): string {
  if (!activeAccent.value) return color;
  return tint(color, toHsl(parseColor(activeAccent.value).rgb));
}

/** Tells the art's purples from the peach details, which every accent keeps. */
export function isBrandPurple(color: string): boolean {
  const { h, s } = toHsl(parseColor(color).rgb);
  return s > 0 && h >= 240 && h <= 290;
}

const THEME_VARIABLES = Object.keys(buildThemeVariables(colorBrand.primary));

/** Overrides the tokens on `<html>`, or clears them if `accent` isn't `#rrggbb`. */
export function applyThemeAccent(accent: unknown): void {
  const { style } = document.documentElement;
  activeAccent.value = isAccentColor(accent) ? accent : "";
  if (!isAccentColor(accent)) {
    THEME_VARIABLES.forEach((name) => style.removeProperty(name));
    return;
  }
  for (const [name, value] of Object.entries(buildThemeVariables(accent))) {
    style.setProperty(name, value);
  }
}
