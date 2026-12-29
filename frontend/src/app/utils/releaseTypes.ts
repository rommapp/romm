import type { ReleaseType } from "@/__generated__";

// A Record, so the compiler flags a type missing from or unknown to the backend.
const RELEASE_TYPE_ORDER: Record<ReleaseType, true> = {
  homebrew: true,
  hack: true,
  color_patch: true,
  translation: true,
  fan_game: true,
  total_conversion: true,
  randomizer: true,
  demake: true,
  port: true,
  prototype: true,
  utility: true,
  tech_demo: true,
  unlicensed: true,
};

/** Every release type, in the order the backend's `ReleaseType` declares them. */
export const RELEASE_TYPES = Object.keys(RELEASE_TYPE_ORDER) as ReleaseType[];

export function releaseTypeLabelKey(value: string): string {
  return `rom.release-type-${value.replaceAll("_", "-")}`;
}

/** The translated label for a release type, or the raw value when unknown. */
export function releaseTypeLabel(
  value: string,
  t: (key: string, defaultMsg: string) => string,
): string {
  return t(releaseTypeLabelKey(value), value);
}
