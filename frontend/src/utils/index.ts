import cronstrue from "cronstrue";
import { formatDistanceToNow } from "date-fns";
import type { RomFileSchema, RomUserStatus } from "@/__generated__";
import type { Config } from "@/stores/config";
import type { Heartbeat } from "@/stores/heartbeat";
import type { DetailedRom, SimpleRom } from "@/stores/roms";

export {
  getDownloadLink,
  getDownloadPath,
  getSoleRomFile,
} from "@/utils/downloadPath";

/**
 * Views configuration object.
 */
export const views: Record<
  number,
  {
    view: string;
    icon: string;
    "size-xl": number;
    "size-lg": number;
    "size-md": number;
    "size-sm": number;
    "size-cols": number;
  }
> = {
  0: {
    view: "small",
    icon: "mdi-view-comfy",
    "size-cols": 4,
    "size-sm": 2,
    "size-md": 2,
    "size-lg": 1,
    "size-xl": 1,
  },
  1: {
    view: "big",
    icon: "mdi-view-module",
    "size-cols": 6,
    "size-sm": 3,
    "size-md": 3,
    "size-lg": 2,
    "size-xl": 2,
  },
  2: {
    view: "list",
    icon: "mdi-view-list",
    "size-cols": 12,
    "size-sm": 12,
    "size-md": 12,
    "size-lg": 12,
    "size-xl": 12,
  },
};

/**
 * Get icon associated to role.
 *
 * @param role The role as string.
 * @returns The mdi icon string.
 */
export function getRoleIcon(role: string) {
  switch (role) {
    case "admin":
      return "mdi-shield-crown-outline";
    case "user":
      return "mdi-account-outline";
    // Legacy roles, kept so any lingering value still renders an icon.
    case "editor":
      return "mdi-file-edit-outline";
    case "viewer":
      return "mdi-book-open-variant-outline";
    default:
      return "mdi-account";
  }
}

/**
 * Convert a cron expression to a human-readable string.
 *
 * @param expression The cron expression to convert.
 * @returns The human-readable string.
 */
export function convertCronExperssion(expression: string) {
  let convertedExpression = cronstrue.toString(expression, { verbose: true });
  convertedExpression =
    convertedExpression.charAt(0).toLocaleLowerCase() +
    convertedExpression.substr(1);
  return convertedExpression;
}

/**
 * Format bytes as human-readable text.
 *
 * @param bytes Number of bytes.
 * @param decimals Number of decimal places to display.
 * @returns Formatted string.
 */
export function formatBytes(bytes: number, decimals = 2) {
  if (bytes === 0) return "0 Bytes";
  const k = 1024;
  const dm = Math.max(0, decimals);
  const sizes = ["B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB"];
  let i = Math.floor(Math.log(bytes) / Math.log(k));
  let value = parseFloat((bytes / Math.pow(k, i)).toFixed(dm));
  // Rounding can land on 1024 ("1024 KB"); report it in the next unit instead.
  if (value >= k && i < sizes.length - 1) {
    i += 1;
    value = parseFloat((bytes / Math.pow(k, i)).toFixed(dm));
  }
  return `${value} ${sizes[i]}`;
}

// fa-IR defaults to the Solar Hijri calendar, but release years and year
// filters are Gregorian, so dates keep one calendar.
const BROWSER_LOCALE_OVERRIDES: Record<string, string> = {
  "fa-IR": "fa-IR-u-ca-gregory",
};

/**
 * Convert locale format from app format (fr_FR) to browser format (fr-FR).
 *
 * @param locale The locale string (e.g., "fr_FR" or "fr-FR").
 * @returns The browser-compatible locale string (e.g., "fr-FR").
 */
export function toBrowserLocale(locale: string): string {
  const tag = locale.replace("_", "-");
  return BROWSER_LOCALE_OVERRIDES[tag] ?? tag;
}

/**
 * Format a timestamp to a human-readable string.
 *
 * @param timestamp The timestamp to format.
 * @param locale The locale to use for formatting (e.g., "fr_FR" or "fr-FR"). Defaults to "en-US".
 * @returns The formatted timestamp.
 */
export function formatTimestamp(
  timestamp: string | null,
  locale: string = "en-US",
) {
  if (!timestamp) return "-";

  const date = new Date(timestamp);
  return date.toLocaleString(toBrowserLocale(locale));
}

/**
 * Format a date to a relative time string (e.g., "3 days ago").
 * @param date The date to format.
 * @returns The relative time string.
 */
export function formatRelativeDate(date: string | Date) {
  return formatDistanceToNow(new Date(date), { addSuffix: true });
}

/**
 * Convert a region code to an emoji.
 *
 * @param region The region code.
 * @returns The corresponding emoji.
 */
export function regionToEmoji(region: string) {
  switch (region.toLowerCase()) {
    case "a":
    case "australia":
      return "🇦🇺";
    case "as":
    case "asia":
      return "🌏";
    case "b":
    case "bra":
    case "brazil":
      return "🇧🇷";
    case "c":
    case "canada":
      return "🇨🇦";
    case "ch":
    case "chn":
    case "china":
      return "🇨🇳";
    case "e":
    case "eu":
    case "eur":
    case "europe":
      return "🇪🇺";
    case "f":
    case "france":
      return "🇫🇷";
    case "fn":
    case "finland":
      return "🇫🇮";
    case "g":
    case "germany":
      return "🇩🇪";
    case "gr":
    case "greece":
      return "🇬🇷";
    case "h":
    case "holland":
      return "🇳🇱";
    case "hk":
    case "hong kong":
      return "🇭🇰";
    case "i":
    case "italy":
      return "🇮🇹";
    case "j":
    case "jp":
    case "japan":
      return "🇯🇵";
    case "k":
    case "korea":
      return "🇰🇷";
    case "nl":
    case "netherlands":
      return "🇳🇱";
    case "no":
    case "norway":
      return "🇳🇴";
    case "r":
    case "russia":
      return "🇷🇺";
    case "s":
    case "spain":
      return "🇪🇸";
    case "sw":
    case "sweden":
      return "🇸🇪";
    case "t":
    case "taiwan":
      return "🇹🇼";
    case "u":
    case "us":
    case "usa":
      return "🇺🇸";
    case "uk":
    case "england":
      return "🇬🇧";
    case "unk":
    case "unknown":
      return "🌎";
    case "unl":
    case "unlicensed":
      return "🌎";
    case "w":
    case "global":
    case "world":
      return "🌎";
    default:
      return region;
  }
}

/**
 * Convert a language code to an emoji.
 *
 * @param language The language code.
 * @returns The corresponding emoji.
 */
export function languageToEmoji(language: string) {
  switch (language.toLowerCase()) {
    case "af":
    case "afrikaans":
      return "🇿🇦";
    case "ar":
    case "arabic":
      return "🇦🇪";
    case "be":
    case "belarusian":
      return "🇧🇾";
    case "bg":
    case "bulgarian":
      return "🇧🇬";
    case "ca":
    case "catalan":
      return "🇦🇩";
    case "cs":
    case "czech":
      return "🇨🇿";
    case "da":
    case "danish":
      return "🇩🇰";
    case "de":
    case "german":
      return "🇩🇪";
    case "el":
    case "greek":
      return "🇬🇷";
    case "en":
    case "english":
      return "🇬🇧";
    case "es":
    case "spanish":
      return "🇪🇸";
    case "et":
    case "estonian":
      return "🇪🇪";
    case "fi":
    case "finnish":
      return "🇫🇮";
    case "fr":
    case "french":
      return "🇫🇷";
    case "he":
    case "hebrew":
      return "🇮🇱";
    case "hi":
    case "hindi":
      return "🇮🇳";
    case "hr":
    case "croatian":
      return "🇭🇷";
    case "hu":
    case "hungarian":
      return "🇭🇺";
    case "hy":
    case "armenian":
      return "🇦🇲";
    case "id":
    case "indonesian":
      return "🇮🇩";
    case "is":
    case "icelandic":
      return "🇮🇸";
    case "it":
    case "italian":
      return "🇮🇹";
    case "ja":
    case "japanese":
      return "🇯🇵";
    case "ko":
    case "korean":
      return "🇰🇷";
    case "la":
    case "latin":
      return "🇻🇦";
    case "lt":
    case "lithuanian":
      return "🇱🇹";
    case "lv":
    case "latvian":
      return "🇱🇻";
    case "mk":
    case "macedonian":
      return "🇲🇰";
    case "nl":
    case "dutch":
      return "🇳🇱";
    case "no":
    case "norwegian":
      return "🇳🇴";
    case "pl":
    case "polish":
      return "🇵🇱";
    case "pt":
    case "portuguese":
      return "🇵🇹";
    case "pt-br":
    case "brazilian portuguese":
      return "🇧🇷";
    case "ro":
    case "romanian":
      return "🇷🇴";
    case "ru":
    case "russian":
      return "🇷🇺";
    case "sk":
    case "slovak":
      return "🇸🇰";
    case "sl":
    case "slovenian":
      return "🇸🇮";
    case "sq":
    case "albanian":
      return "🇦🇱";
    case "sr":
    case "serbian":
      return "🇷🇸";
    case "sv":
    case "swedish":
      return "🇸🇪";
    case "th":
    case "thai":
      return "🇹🇭";
    case "tr":
    case "turkish":
      return "🇹🇷";
    case "uk":
    case "ukrainian":
      return "🇺🇦";
    case "vi":
    case "vietnamese":
      return "🇻🇳";
    case "zh":
    case "chinese":
      return "🇨🇳";
    case "nolang":
    case "no language":
      return "🌎";
    default:
      return language;
  }
}

/** The EmulatorJS cores per platform the backend serves on the heartbeat. */
export type EJSCoresMaps = Pick<
  Heartbeat["EMULATION"],
  "EJS_CORES" | "EJS_NIGHTLY_CORES"
>;

/**
 * Get the supported EJS cores for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param maps The core maps, from the heartbeat's `EMULATION`.
 * @param netplayEnabled Pull nightly cores if netplay is enabled.
 * @returns An array of supported cores.
 */
export function getSupportedEJSCores(
  platformSlug: string,
  maps: EJSCoresMaps,
  netplayEnabled: boolean = false,
): string[] {
  const coresMap = netplayEnabled
    ? { ...maps.EJS_CORES, ...maps.EJS_NIGHTLY_CORES }
    : maps.EJS_CORES;
  return coresMap[platformSlug.toLowerCase()] ?? [];
}

/**
 * Whether an EJS core ships only as a threaded build; a core added here gets
 * the cross-origin isolated document it needs from the v2 launch view (see
 * `useIsolatedLaunch`).
 *
 * @param core The core name.
 * @returns True if threads are required, false otherwise.
 */
export function areThreadsRequiredForEJSCore(core: string): boolean {
  return ["dosbox_pure", "ppsspp", "azahar"].includes(core);
}

const canvas = document.createElement("canvas");
const gl =
  canvas.getContext("webgl") || canvas.getContext("experimental-webgl");

/**
 * Resolve a platform slug through the configured version remap.
 *
 * @param platformSlug The platform slug.
 * @param config Optional configuration object.
 * @returns The remapped slug, or the original when no remap applies.
 */
export function resolvePlatformSlug(platformSlug: string, config?: Config) {
  return config?.PLATFORMS_VERSIONS[platformSlug] || platformSlug;
}

/**
 * Check if EJS emulation is supported for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isEJSEmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_EMULATOR_JS) return false;

  const slug = resolvePlatformSlug(platformSlug, config);
  return (
    getSupportedEJSCores(slug, heartbeat.EMULATION, config?.EJS_NETPLAY_ENABLED)
      .length > 0 && gl instanceof WebGLRenderingContext
  );
}

// This is a workaround to set the control scheme for Sega systems using the same cores
const _EJS_CONTROL_SCHEMES = {
  segacd: "segaCD",
  sega32: "sega32x",
  gamegear: "segaGG",
  sms: "segaMS",
  "sega-mark-iii": "segaMS",
  "sega-master-system-ii": "segaMS",
  "master-system-super-compact": "segaMS",
  "master-system-girl": "segaMS",
  genesis: "segaMD",
  "sega-mega-drive-2-slash-genesis": "segaMD",
  "sega-mega-jet": "segaMD",
  "mega-pc": "segaMD",
  "tera-drive": "segaMD",
  "sega-nomad": "segaMD",
  saturn: "segaSaturn",
};

type EJSControlSlug = keyof typeof _EJS_CONTROL_SCHEMES;

/**
 * Get the control scheme for a given platform.
 *
 * @param platformSlug The platform slug.
 * @returns The control scheme.
 */
export function getControlSchemeForPlatform(
  platformSlug: string,
): string | null {
  return platformSlug in _EJS_CONTROL_SCHEMES
    ? _EJS_CONTROL_SCHEMES[platformSlug as EJSControlSlug]
    : null;
}

/**
 * Check if Ruffle emulation is supported for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isRuffleEmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_RUFFLE_RS) return false;
  return isWebGamePlatform(platformSlug, config);
}

/** Whether a platform holds browser games, each of which is either Flash or HTML5. */
function isWebGamePlatform(platformSlug: string, config?: Config) {
  const slug = resolvePlatformSlug(platformSlug, config);
  return ["flash", "browser"].includes(slug.toLowerCase());
}

/**
 * Check if js-dos emulation is supported for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isJsDosEmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_JSDOS) return false;

  const slug = resolvePlatformSlug(platformSlug, config);
  return ["win3x", "win9x"].includes(slug.toLowerCase());
}

/**
 * Check if a ROM is a js-dos bundle, or a folder with one at its top level.
 *
 * js-dos panics on anything that is not an archive carrying
 * `.jsdos/dosbox.conf`.
 *
 * @param rom The ROM to check.
 * @returns True if the ROM has a js-dos bundle to boot, false otherwise.
 */
export function hasJsDosBundle(rom: SimpleRom | null | undefined) {
  return rom?.has_jsdos_bundle === true;
}

/**
 * Pick the js-dos bundle to boot, so the server sends that file instead of
 * zipping the folder.
 *
 * @param rom The ROM to boot.
 * @returns The bundle's file ID in a list, or an empty list if there is none.
 */
export function jsDosBundleFileIds(rom: DetailedRom): number[] {
  const bundle = rom.files.find(
    (file) =>
      file.is_top_level &&
      !file.missing_from_fs &&
      file.file_name.toLowerCase().endsWith(".jsdos"),
  );
  return bundle ? [bundle.id] : [];
}

/**
 * Check if PICO-8 emulation is supported for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isPico8EmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_PICO8) return false;

  const slug = resolvePlatformSlug(platformSlug, config);
  return slug.toLowerCase() === "pico";
}

/**
 * Check if a ROM file is a PICO-8 cartridge.
 *
 * `fs_extension` holds only `png` for a `.p8.png` cart: the backend joins
 * multi-part extensions from letter-only segments, and `p8` has a digit.
 *
 * @param rom The ROM to check.
 * @returns True if the file is a PICO-8 cartridge, false otherwise.
 */
export function isPico8Rom(rom: SimpleRom | null | undefined) {
  const name = rom?.fs_name.toLowerCase();
  return name?.endsWith(".p8") === true || name?.endsWith(".p8.png") === true;
}

/**
 * Check if EasyRPG emulation is supported for a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isEasyRpgEmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_EASYRPG) return false;

  const slug = resolvePlatformSlug(platformSlug, config);
  return slug.toLowerCase() === "rpg-maker";
}

/**
 * Check if a ROM is an extracted RPG Maker 2000/2003 game folder.
 *
 * The web player fetches each file on demand, so it cannot read an archive.
 *
 * @param rom The ROM to check.
 * @returns True if the ROM is a game folder, false otherwise.
 */
export function isEasyRpgGame(rom: SimpleRom | null | undefined) {
  return rom?.is_easyrpg_game === true;
}

const PARCHMENT_PLATFORMS = ["z-machine", "glulx", "hugo", "tads"];

/**
 * Check if Parchment can run a given platform's interactive fiction.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isParchmentEmulationSupported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_PARCHMENT) return false;

  const slug = resolvePlatformSlug(platformSlug, config);
  return PARCHMENT_PLATFORMS.includes(slug.toLowerCase());
}

/**
 * Check if a ROM has a story file for Parchment, or is a zip that may hold one.
 *
 * @param rom The ROM to check.
 * @returns True if there is a file to try, false otherwise.
 */
export function hasParchmentStory(rom: SimpleRom | null | undefined) {
  if (!rom) return false;
  // The extension of `game.gblorb.zip` is `gblorb.zip`.
  return rom.has_if_story || /(^|\.)zip$/i.test(rom.fs_extension);
}

/**
 * Check if HTML5 games can be played on a given platform.
 *
 * @param platformSlug The platform slug.
 * @param heartbeat The heartbeat object.
 * @param config Optional configuration object.
 * @returns True if supported, false otherwise.
 */
export function isHtml5Supported(
  platformSlug: string,
  heartbeat: Heartbeat,
  config?: Config,
) {
  if (heartbeat.EMULATION.DISABLE_HTML5) return false;
  return isWebGamePlatform(platformSlug, config);
}

/**
 * Check if a ROM is an HTML page, or an extracted folder with one to start from.
 *
 * @param rom The ROM to check.
 * @returns True if the ROM is an HTML5 game, false otherwise.
 */
export function isHtml5Game(rom: SimpleRom | null | undefined) {
  return rom?.is_html5_game === true;
}

export type PlayingStatus =
  RomUserStatus | "backlogged" | "now_playing" | "hidden";

/**
 * Map of ROM statuses to their corresponding emoji and i18n key.
 */
export const romStatusMap: Record<
  PlayingStatus,
  { emoji: string; i18nKey: string }
> = {
  backlogged: {
    emoji: "🔜",
    i18nKey: "rom.status-backlogged",
  },
  now_playing: {
    emoji: "🕹️",
    i18nKey: "rom.status-now-playing",
  },
  incomplete: {
    emoji: "🚧",
    i18nKey: "rom.status-incomplete",
  },
  finished: { emoji: "🏁", i18nKey: "rom.status-finished" },
  completed_100: {
    emoji: "💯",
    i18nKey: "rom.status-completed-100",
  },
  retired: { emoji: "🏴", i18nKey: "rom.status-retired" },
  never_playing: {
    emoji: "🚫",
    i18nKey: "rom.status-never-playing",
  },
  hidden: { emoji: "👻", i18nKey: "rom.status-hidden" },
};

/**
 * Get the emoji for a given ROM status.
 *
 * @param status The ROM status.
 * @returns The corresponding emoji.
 */
export function getEmojiForStatus(status: PlayingStatus) {
  if (status) {
    return romStatusMap[status].emoji;
  } else {
    return null;
  }
}

/**
 * Get the i18n key for a given ROM status.
 *
 * @param status The ROM status.
 * @returns The corresponding i18n key (e.g., "rom.status-backlogged").
 */
export function getI18nKeyForStatus(status: PlayingStatus): string | null {
  return romStatusMap[status]?.i18nKey ?? null;
}

export function isNintendoDSFile(rom: SimpleRom): boolean {
  return ["cia", "nds", "3ds", "dsi"].includes(rom.fs_extension.toLowerCase());
}

export function getNintendoDSFiles(
  rom: DetailedRom | SimpleRom,
): RomFileSchema[] {
  // `files` only ships on DetailedRom. Gallery surfaces pass SimpleRom,
  // where the inner-file check is impossible: return an empty list so
  // the caller falls back to the extension check.
  const files = (rom as DetailedRom).files;
  if (!files) return [];
  return files.filter((file) => {
    const fileName = file.file_name.toLowerCase();
    return (
      fileName.endsWith(".cia") ||
      fileName.endsWith(".nds") ||
      fileName.endsWith(".3ds") ||
      fileName.endsWith(".dsi")
    );
  });
}

/**
 * Check if a ROM is a valid NDS/3DS/DSi game.
 *
 * Accepts both SimpleRom (gallery cards) and DetailedRom (detail view).
 * With SimpleRom the inner-file check is skipped, only the root
 * extension counts, which is what every gallery surface can ever see.
 */
export function isNintendoDSRom(rom: DetailedRom | SimpleRom): boolean {
  if (
    !["3ds", "nds", "new-nintendo-3ds", "nintendo-dsi"].includes(
      rom.platform_slug,
    )
  )
    return false;

  const hasValidExtension = isNintendoDSFile(rom);
  const hasValidFile = getNintendoDSFiles(rom).length > 0;

  return hasValidExtension || hasValidFile;
}

/**
 * Get the icon for a given platform category.
 *
 * @param category The platform category.
 * @returns The corresponding icon.
 */
export function platformCategoryToIcon(category: string) {
  if (!category) return "";
  switch (category.toLowerCase()) {
    case "console":
      return "mdi-gamepad-variant";
    case "computer":
      return "mdi-desktop-classic";
    case "portable console":
      return "mdi-nintendo-game-boy";
    case "arcade":
      return "mdi-gamepad-circle";
    case "operating system":
      return "mdi-monitor-shimmer";
    case "platform":
      return "mdi-desktop-tower-monitor";
    case "unknown":
    default:
      return "";
  }
}

export const FRONTEND_RESOURCES_PATH = "/assets/romm/resources";

export const CD_BASED_SYSTEMS = new Set([
  "3do", // 3DO
  "amiga-cd32", // Amiga CD32
  "atari-jaguar-cd", // Atari Jaguar CD
  "philips-cd-i", // Philips CD-i
  "commodore-cdtv", // Commodore CDTV
  "dc", // Dreamcast
  "fm-towns", // FM Towns
  "hyperscan", // HyperScan
  "laseractive", // LaserActive
  "neo-geo-cd", // Neo Geo CD
  "ngc", // Nintendo GameCube
  "pc-fx", // PC-FX
  "psx", // PlayStation
  "ps2", // PlayStation 2
  "ps3", // PlayStation 3
  "ps4", // PlayStation 4
  "ps5", // PlayStation 5
  "psp", // PlayStation Portable
  "segacd", // Sega CD
  "series-x-s", // Xbox Series X/S
  "saturn", // Sega Saturn
  "super-nes-cd-rom-system", // Super NES CD-ROM System
  "tandy-vis", // Tandy Video Information System
  "turbografx-cd", // TurboGrafx-CD
  "vflash", // V.Flash
  "wii", // Wii
  "wiiu", // Wii U
  "xbox", // Xbox
  "xbox360", // Xbox 360
  "xboxone", // Xbox One
]);

export function isCDBasedSystem(platformSlug: string): boolean {
  return CD_BASED_SYSTEMS.has(platformSlug.toLowerCase());
}

export const ARCADE_SYSTEMS = new Set([
  "arcade",
  "atomiswave",
  "chihiro",
  "daphne",
  "dice",
  "fba",
  "fbneo",
  "gaelco",
  "hikaru",
  "lindbergh",
  "mame",
  "mame-advmame",
  "model2",
  "model3",
  "namco2x6",
  "namco3xx",
  "naomi",
  "naomi2",
  "naomigd",
  "neogeoaes",
  "neogeomvs",
  "singe",
  "stv",
  "teknoparrot",
  "triforce",
  "type-x",
]);

export function isArcadeSystem(platformSlug: string): boolean {
  return ARCADE_SYSTEMS.has(platformSlug.toLowerCase());
}

// Mirrors the backend's SWITCH_PLATFORM_SLUGS.
const SWITCH_SYSTEMS = new Set(["switch", "switch-2"]);

export function isSwitchSystem(platformSlug: string): boolean {
  return SWITCH_SYSTEMS.has(platformSlug.toLowerCase());
}

/** Fisher-Yates shuffle returning a new array. `random` is injectable so
 *  callers can make shuffled output deterministic under test. */
export function shuffled<T>(
  items: T[],
  random: () => number = Math.random,
): T[] {
  const result = [...items];
  for (let index = result.length - 1; index > 0; index -= 1) {
    const target = Math.floor(random() * (index + 1));
    [result[index], result[target]] = [result[target]!, result[index]!];
  }
  return result;
}
