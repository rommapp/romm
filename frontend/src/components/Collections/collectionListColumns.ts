// Collections list-mode column geometry + sort metadata. Shared between
// CollectionListHeader (clickable column titles) and CollectionListRow
// (body rows) so the title row and every row underneath line up and
// surface the same sortable columns.
//
// Four columns: name (stretches) + kind (120px, standard/smart/virtual)
// + game count + total size (96px each, right-aligned).

export type CollectionListSortKey =
  "name" | "kind" | "rom_count" | "fs_size_bytes";

export interface CollectionListColumn {
  /** Unique column id. */
  key: CollectionListSortKey;
  /** i18n key for the header label: resolved in CollectionListHeader. */
  labelKey: string;
  /** Sort axis when the column is sortable; omitted for display-only columns. */
  sortKey?: CollectionListSortKey;
  align?: "start" | "end";
}

export const COLLECTION_LIST_COLUMNS: readonly CollectionListColumn[] = [
  { key: "name", labelKey: "common.name", sortKey: "name", align: "start" },
  { key: "kind", labelKey: "common.kind", sortKey: "kind", align: "start" },
  {
    key: "rom_count",
    labelKey: "common.games",
    sortKey: "rom_count",
    align: "end",
  },
  {
    key: "fs_size_bytes",
    labelKey: "common.size",
    sortKey: "fs_size_bytes",
    align: "end",
  },
];

export const COLLECTION_LIST_GRID_TEMPLATE = "minmax(0, 1fr) 120px 96px 96px";
