// Platforms list-mode column geometry. Shared between PlatformListHeader
// and PlatformListRow so the title row and every body row line up.
//
// Six columns: name (stretches) + family + category + generation +
// playable + game count (right-aligned). The three metadata columns +
// playable surface the same axes the toolbar can group by: so a user
// reading the list in a flat order can still see what would have
// separated them. The narrow-viewport template drops every metadata
// column to keep the row legible without horizontal scroll.

export type PlatformSortKey =
  "name" | "family" | "category" | "generation" | "playable" | "rom_count";

export interface PlatformColumn {
  key: PlatformSortKey;
  labelKey: string;
  sortable: boolean;
  align?: "start" | "end" | "center";
}

export const PLATFORM_COLUMNS: readonly PlatformColumn[] = [
  { key: "name", labelKey: "common.name", sortable: true, align: "start" },
  {
    key: "family",
    labelKey: "platform.family",
    sortable: true,
    align: "start",
  },
  {
    key: "category",
    labelKey: "platform.category",
    sortable: true,
    align: "start",
  },
  {
    key: "generation",
    labelKey: "platform.generation",
    sortable: true,
    align: "start",
  },
  {
    key: "playable",
    labelKey: "platform.playable",
    sortable: true,
    align: "center",
  },
  { key: "rom_count", labelKey: "common.games", sortable: true, align: "end" },
];

export const PLATFORM_LIST_GRID_TEMPLATE =
  "minmax(0, 1fr) 160px 130px 110px 88px 96px";

// Label helpers shared by the row and the index view's group-by
// computeds, so the two surfaces never disagree on how a category or
// generation should be written.

/** Prettify an IGDB-style snake_case category ("portable_console" →
 *  "Portable console"). Empty string returns empty so the caller can
 *  decide on a placeholder. */
export function prettifyPlatformCategory(raw: string): string {
  return raw
    .split("_")
    .map((part) => (part ? part.charAt(0).toUpperCase() + part.slice(1) : part))
    .join(" ");
}
