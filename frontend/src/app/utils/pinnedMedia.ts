// What the Overview tab shows: the user's pinned media, or a default
// selection (screenshots and videos) until they pin or unpin anything.
import type { RomArtworkSchema, RomFileSchema } from "@/__generated__";
import type { MediaShelfItem } from "@/app/components/GameDetails/MediaShelf.vue";
import type { DetailedRom } from "@/app/stores/roms";
import {
  canRenderJxl,
  isRenderableImageExtension,
} from "@/app/utils/imageSupport";
import { mediaKey } from "@/app/utils/mediaKeys";
import { versionedRomFileUrl } from "@/app/utils/romFiles";
import i18n from "@/locales";

// Mirrors PINNED_MEDIA_MAX_ITEMS in backend/models/rom.py.
export const PINNED_MEDIA_MAX_ITEMS = 100;

// Previewable image extensions for screenshots in the game folder. Mirrors
// the canonical "Web Images" set.
const SCREENSHOT_EXTENSIONS = new Set([
  "png",
  "jpg",
  "jpeg",
  "webp",
  "gif",
  "bmp",
  "avif",
  "jxl",
]);

export function romFolderScreenshots(rom: DetailedRom): RomFileSchema[] {
  return (rom.files ?? []).filter((file) => {
    const rel = file.full_path.replace(rom.full_path, "").replace(/^\//, "");
    const firstSegment = rel.split("/")[0]?.toLowerCase();
    if (firstSegment !== "screenshots" && firstSegment !== "screenshot") {
      return false;
    }
    const ext = file.file_name.split(".").pop()?.toLowerCase() ?? "";
    return isRenderableImageExtension(ext, SCREENSHOT_EXTENSIONS);
  });
}

function screenshotItems<T>(
  list: T[],
  keyOf: (entry: T) => string,
  urlOf: (entry: T) => string,
): MediaShelfItem[] {
  return list.map((entry, i) => ({
    key: keyOf(entry),
    label: i18n.global.t("rom.screenshot-num", { n: i + 1 }),
    url: urlOf(entry),
  }));
}

function mediaSources(rom: DetailedRom) {
  return {
    screenshots: [
      ...screenshotItems(
        rom.merged_screenshots ?? [],
        mediaKey.scraped,
        (url) => url,
      ),
      ...screenshotItems(
        romFolderScreenshots(rom),
        (file) => mediaKey.file(file.id),
        versionedRomFileUrl,
      ),
    ],
    userScreenshots: screenshotItems(
      rom.all_user_screenshots ?? [],
      (shot) => mediaKey.screenshot(shot.id),
      (shot) => shot.download_path,
    ),
    artwork: romArtworkItems(rom),
  };
}

const SLOT_LABEL_KEYS: Record<string, string> = {
  cover: "rom.media-cover",
  hero: "rom.media-hero",
  title_screen: "rom.media-title-screen",
  logo: "rom.media-logo",
  marquee: "rom.media-marquee",
  bezel: "rom.media-bezel",
  fanart: "rom.media-fanart",
  box3d: "rom.media-box3d",
  box2d: "rom.media-box2d",
  box2d_back: "rom.media-box2d-back",
  box2d_side: "rom.media-box2d-side",
  physical: "rom.media-physical",
  miximage: "rom.media-miximage",
  miximage_v2: "rom.media-miximage-v2",
  video: "rom.media-video",
  video_normalized: "rom.media-video-normalized",
};

const EXTRA_DISC_SLOT = /_disc(\d+)$/;

/** The display name of an artwork slot, or the slot id when it has none. */
export function artworkSlotLabel(slot: string): string {
  const key = SLOT_LABEL_KEYS[slot];
  return key ? i18n.global.t(key) : slot;
}

function artworkLabel(entry: RomArtworkSchema, hasExtraDiscs: boolean): string {
  if (entry.slot === "file") {
    return (entry.file_name ?? "").replace(/\.[^.]+$/, "");
  }
  const isDiscArt =
    EXTRA_DISC_SLOT.test(entry.slot) ||
    (entry.slot === "physical" && entry.disc != null && hasExtraDiscs);
  if (isDiscArt && entry.disc != null) {
    return i18n.global.t("rom.media-physical-disc", { n: entry.disc });
  }
  return artworkSlotLabel(entry.slot);
}

/** The URL of the file the backend picked for an artwork slot, or null when none. */
export function artworkSlotUrl(
  rom: Pick<DetailedRom, "resolved_artwork">,
  slot: string,
): string | null {
  return (
    rom.resolved_artwork?.find((entry) => entry.slot === slot)?.url ?? null
  );
}

// The backend picks which file fills each slot; this adds labels, clip posters
// and the YouTube embed. The Media tab's Artwork subtab lists the same items.
export function romArtworkItems(rom: DetailedRom): MediaShelfItem[] {
  const fanartUrl = artworkSlotUrl(rom, "fanart");
  const artwork = (rom.resolved_artwork ?? []).filter(
    (entry) =>
      // Without a banner of its own, the hero slot repeats the fan art.
      (!(entry.slot === "hero" && entry.url === fanartUrl) &&
        !entry.file_name?.toLowerCase().endsWith(".jxl")) ||
      canRenderJxl(),
  );
  const hasExtraDiscs = artwork.some((entry) =>
    EXTRA_DISC_SLOT.test(entry.slot),
  );
  // A still shown in each clip's box until it plays.
  const poster =
    artwork.find((entry) => entry.slot === "title_screen")?.url ??
    rom.merged_screenshots?.[0];

  const items = artwork.map((entry): MediaShelfItem => ({
    key:
      entry.slot === "file" && entry.file_id != null
        ? mediaKey.file(entry.file_id)
        : mediaKey.artwork(entry.slot),
    label: artworkLabel(entry, hasExtraDiscs),
    url: entry.url,
    isVideo: entry.is_video ?? false,
    ...(entry.is_video && poster ? { poster } : {}),
  }));

  const youtubeId =
    rom.manual_metadata?.youtube_video_id || rom.youtube_video_id;
  if (youtubeId) {
    const firstFile = artwork.findIndex((entry) => entry.slot === "file");
    items.splice(firstFile === -1 ? items.length : firstFile, 0, {
      key: mediaKey.artwork("youtube"),
      label: i18n.global.t("rom.media-youtube"),
      url: "",
      youtubeId,
    });
  }
  return items;
}

// Capped so the first toggle can always save the defaults it starts from.
function defaultKeys({
  screenshots,
  artwork,
}: ReturnType<typeof mediaSources>): string[] {
  return [
    ...screenshots,
    ...artwork.filter((entry) => entry.isVideo || entry.youtubeId),
  ]
    .map((item) => item.key)
    .slice(0, PINNED_MEDIA_MAX_ITEMS);
}

export function defaultPinnedMediaKeys(rom: DetailedRom): string[] {
  return defaultKeys(mediaSources(rom));
}

export function pinnedMediaKeys(rom: DetailedRom): string[] {
  return rom.rom_user?.pinned_media ?? defaultPinnedMediaKeys(rom);
}

// Keys whose media is gone (a rescrape, a deleted file, a screenshot made
// private) are skipped rather than pruned, so they return with the media.
export function resolvePinnedMedia(rom: DetailedRom): MediaShelfItem[] {
  const sources = mediaSources(rom);
  const byKey = new Map(
    [
      ...sources.screenshots,
      ...sources.userScreenshots,
      ...sources.artwork,
    ].map((item) => [item.key, item]),
  );
  const keys = rom.rom_user?.pinned_media ?? defaultKeys(sources);
  return keys.flatMap((key) => byKey.get(key) ?? []);
}

export function togglePinnedMediaKey(keys: string[], key: string): string[] {
  return keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key];
}
