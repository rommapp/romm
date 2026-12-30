import shippedIcons from "virtual:platform-icons";

const PLATFORM_ICON_DIR = "/assets/platforms";
export const DEFAULT_PLATFORM_ICON = `${PLATFORM_ICON_DIR}/default.svg`;

export function platformSlugKey(slug: string): string {
  return slug.trim().toLowerCase();
}

/** Public URL of the icon shipped for `slug`, or null when none ships. */
export function shippedPlatformIconUrl(slug: string): string | null {
  const file = shippedIcons.get(platformSlugKey(slug));
  return file ? `${PLATFORM_ICON_DIR}/${file}` : null;
}

/** Prefers `fsSlug` when it ships an icon, since mapped folders share a `slug`. */
export function platformIconSlug(
  slug?: string | null,
  fsSlug?: string | null,
): string {
  return (fsSlug && shippedPlatformIconUrl(fsSlug) ? fsSlug : slug) ?? "";
}

/** Icon URL for a platform: `fsSlug` first, then `slug`, then the default. */
export function platformIconUrl(
  slug?: string | null,
  fsSlug?: string | null,
): string {
  return (
    shippedPlatformIconUrl(platformIconSlug(slug, fsSlug)) ??
    DEFAULT_PLATFORM_ICON
  );
}
