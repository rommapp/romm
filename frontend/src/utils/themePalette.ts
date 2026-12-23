import { colorBrand, colorDark, colorLight } from "@/tokens";

type Rgb = [r: number, g: number, b: number];
interface Hsl {
  h: number;
  s: number;
  l: number;
}

const HEX = /^#[0-9a-f]{6}$/i;
const WHITE: Rgb = [255, 255, 255];

const MIN_CONTRAST = 4.5;
// Accent text also sits on accent-tinted washes, which cost some contrast.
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

function toHsl([r, g, b]: Rgb): Hsl {
  const max = Math.max(r, g, b) / 255;
  const min = Math.min(r, g, b) / 255;
  const d = max - min;
  const l = (max + min) / 2;
  if (d === 0) return { h: 0, s: 0, l };
  const [rn, gn, bn] = [r / 255, g / 255, b / 255];
  let h: number;
  if (max === rn) h = ((gn - bn) / d + 6) % 6;
  else if (max === gn) h = (bn - rn) / d + 2;
  else h = (rn - gn) / d + 4;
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

function shift(color: Hsl, by: number): Hsl {
  return { ...color, l: Math.min(1, Math.max(0, color.l + by)) };
}

/** Moves lightness by `step` until `color` reaches `target` against `against`. */
function reach(color: Hsl, against: Rgb, target: number, step: number): Hsl {
  let out = color;
  while (contrastRgb(toRgb(out), against) < target && out.l > 0 && out.l < 1) {
    out = shift(out, step);
  }
  return out;
}

/** The brand tokens for each scheme, derived from one accent color. */
export function buildBrandPalette(accent: string) {
  const seed = toHsl(parseColor(accent).rgb);
  const darkPanel = parseColor(colorDark.panel).rgb;
  const lightPanel = parseColor(colorLight.panel).rgb;
  const lighten = (c: Hsl) => reach(c, darkPanel, TEXT_CONTRAST, 0.01);
  const darken = (c: Hsl) => reach(c, lightPanel, TEXT_CONTRAST, -0.01);

  // Keep near-black and near-white seeds off the ends so hover still differs.
  const base = { ...seed, l: Math.min(0.85, Math.max(0.2, seed.l)) };
  const dark = lighten(base);
  const light = darken(base);
  const darkSolid = reach(base, WHITE, MIN_CONTRAST, -0.01);
  const muted = { ...base, s: base.s * 0.65 };

  return {
    dark: {
      primary: toHex(dark),
      hover: toHex(shift(dark, 0.1)),
      // A fill under white text, so it darkens the solid rather than `primary`.
      pressed: toHex(shift(darkSolid, -0.08)),
      solid: toHex(darkSolid),
      secondary: toHex(lighten(muted)),
    },
    light: {
      primary: toHex(light),
      hover: toHex(shift(light, -0.07)),
      pressed: toHex(shift(light, -0.12)),
      solid: toHex(light),
      secondary: toHex(darken(muted)),
    },
  };
}

function tint(token: string, accent: Hsl): string {
  const { rgb, alpha } = parseColor(token);
  const surface = toHsl(rgb);
  const brandSaturation = toHsl(parseColor(colorBrand.primary).rgb).s;
  const [r, g, b] = toRgb({
    ...surface,
    h: accent.h,
    s: surface.s * Math.min(1, accent.s / brandSaturation),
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

const THEME_VARIABLES = Object.keys(buildThemeVariables(colorBrand.primary));

/** Overrides the tokens on `<html>`; anything but `#rrggbb` restores them. */
export function applyThemeAccent(accent: unknown): void {
  const { style } = document.documentElement;
  if (!isAccentColor(accent)) {
    THEME_VARIABLES.forEach((name) => style.removeProperty(name));
    return;
  }
  for (const [name, value] of Object.entries(buildThemeVariables(accent))) {
    style.setProperty(name, value);
  }
}
