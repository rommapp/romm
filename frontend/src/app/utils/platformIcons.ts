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

/**
 * The slug whose icon represents a platform. A mapped folder shares its `slug`
 * with the main platform, so an icon shipped for the folder name wins.
 */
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
