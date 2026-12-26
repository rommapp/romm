// Metadata-provider registry: single source of truth for the small
// provider chips that appear next to a ROM (gallery list rows, scan
// rows, future surfaces). One entry per provider gives label + logo
// path + (optional) brand-colour background; consumers iterate and
// filter to the providers whose id field is populated on the ROM.
import type { SimpleRom } from "@/app/stores/roms";

/** Subset of `SimpleRom` fields that hold a matched provider id. Keying
 * the list against this type means a typo or a removed field is a
 * compile error, not a silent miss. */
export type ProviderIdKey =
  | "hasheous_id"
  | "igdb_id"
  | "ss_id"
  | "moby_id"
  | "launchbox_id"
  | "ra_id"
  | "flashpoint_id"
  | "hltb_id"
  | "demozoo_id"
  | "pouet_id"
  | "csdb_id"
  | "steam_id"
  | "gog_id"
  | "arcadedb_id"
  | "ifdb_id"
  | "gamelist_id"
  | "libretro_id";

export interface MetadataProvider {
  /** Field on `SimpleRom` that holds this provider's match id. */
  key: ProviderIdKey;
  /** Short brand name (e.g. "IGDB"), used as the gallery filter label. */
  name: string;
  /** Tooltip and chip `alt` text, translated with `name` as `provider`. */
  titleKey: "rom.provider-match" | "rom.verified-with";
  /** File under `/assets/scrappers/`. */
  logo: string;
  /** Brand background tint when the logo needs one to read on the chip
   * (LaunchBox ships a white isotype that disappears on a light chip). */
  bg?: string;
}

export const METADATA_PROVIDERS: readonly MetadataProvider[] = [
  {
    key: "hasheous_id",
    name: "Hasheous",
    titleKey: "rom.verified-with",
    logo: "hasheous.png",
  },
  {
    key: "igdb_id",
    name: "IGDB",
    titleKey: "rom.provider-match",
    logo: "igdb.png",
  },
  {
    key: "ss_id",
    name: "ScreenScraper",
    titleKey: "rom.provider-match",
    logo: "ss.png",
  },
  {
    key: "moby_id",
    name: "MobyGames",
    titleKey: "rom.provider-match",
    logo: "moby.png",
  },
  {
    key: "launchbox_id",
    name: "LaunchBox",
    titleKey: "rom.provider-match",
    logo: "launchbox.png",
    bg: "#185a7c",
  },
  {
    key: "ra_id",
    name: "RetroAchievements",
    titleKey: "rom.provider-match",
    logo: "ra.png",
  },
  {
    key: "flashpoint_id",
    name: "Flashpoint",
    titleKey: "rom.provider-match",
    logo: "flashpoint.png",
  },
  {
    key: "hltb_id",
    name: "HowLongToBeat",
    titleKey: "rom.provider-match",
    logo: "hltb.png",
  },
  {
    key: "demozoo_id",
    name: "Demozoo",
    titleKey: "rom.provider-match",
    logo: "demozoo.png?v=2",
  },
  {
    key: "pouet_id",
    name: "Pouët",
    titleKey: "rom.provider-match",
    logo: "pouet.png?v=2",
  },
  {
    key: "csdb_id",
    name: "CSDb",
    titleKey: "rom.provider-match",
    logo: "csdb.png",
  },
  {
    key: "steam_id",
    name: "Steam",
    titleKey: "rom.provider-match",
    logo: "steam.png",
  },
  {
    key: "gog_id",
    name: "GOG",
    titleKey: "rom.provider-match",
    logo: "gog.png",
  },
  {
    key: "arcadedb_id",
    name: "Arcade Database",
    titleKey: "rom.provider-match",
    logo: "arcadedb.png",
  },
  {
    key: "ifdb_id",
    name: "IFDB",
    titleKey: "rom.provider-match",
    logo: "ifdb.png",
  },
  {
    key: "gamelist_id",
    name: "ES-DE",
    titleKey: "rom.provider-match",
    logo: "esde.png",
  },
  {
    key: "libretro_id",
    name: "Libretro",
    titleKey: "rom.provider-match",
    logo: "libretro.png",
  },
];

/** Filter slug (matching the backend MetadataSource) for a provider id key. */
function providerSlug(key: ProviderIdKey): string {
  return key.replace(/_id$/, "");
}

/** Options for the gallery "metadata provider" filter, derived from the
 * registry so it stays the single source of truth. `value` is the slug the
 * backend filter expects; `title` is the brand name. */
export const METADATA_PROVIDER_FILTER_OPTIONS: {
  value: string;
  title: string;
}[] = METADATA_PROVIDERS.map((p) => ({
  value: providerSlug(p.key),
  title: p.name,
}));

/** Name and logo per backend MetadataSource slug, in registry order.
 * TheGamesDB has no ROM chip, but its ids still count in match stats. */
export const METADATA_SOURCE_INFO: ReadonlyMap<
  string,
  { name: string; logo: string }
> = new Map([
  ...METADATA_PROVIDERS.map(
    (p) => [providerSlug(p.key), { name: p.name, logo: p.logo }] as const,
  ),
  ["tgdb", { name: "TheGamesDB", logo: "tgdb.png" }],
]);

/** Returns the providers whose id field is populated on the given ROM. */
export function activeProviders(rom: SimpleRom): MetadataProvider[] {
  return METADATA_PROVIDERS.filter((p) => Boolean(rom[p.key]));
}
