/** A run of items, `last` inclusive. An empty range is `EMPTY_RANGE`. */
export interface ItemRange {
  first: number;
  last: number;
}

/** A run of lines, `last` inclusive. */
export type LineRange = ItemRange;

export const EMPTY_RANGE: Readonly<ItemRange> = { first: 0, last: -1 };

export type Orientation = "vertical" | "horizontal";

/** A main-axis size: one number for every item, or one per item. */
export type ItemSize = number | ((item: unknown, index: number) => number);

export type ItemKey = string | number;

/** Where a section starts. The item at `start` is the section's header; the
 *  items after it, up to the next `start`, are its body. Other fields are
 *  ignored, so a consumer's own bucket objects can be passed as they are. */
export interface ScrollSection {
  start: number;
}

/** A shift applied to every item after `fromIndex`; see `offsetShift`. */
export interface OffsetShift {
  fromIndex: number;
  px: number;
}

export interface ScrollToIndexOptions {
  smooth?: boolean;
  align?: "start" | "nearest";
  /** Pixels of viewport to leave above the target item: typically the
   * height of the `#sticky` band, so the row lands just below the
   * pinned toolbar instead of behind it. Default 0. */
  stickyOffset?: number;
}

/** One probe of a binary search over the offset table. */
export interface SearchStep {
  lo: number;
  hi: number;
  mid: number;
  /** The value read at `mid`: a line's end or start. */
  probe: number;
  /** True when the search continued after `mid`. */
  goesRight: boolean;
}

export interface RenderedCell {
  item: unknown;
  index: number;
  key: ItemKey;
}

export interface RenderedLine {
  key: ItemKey;
  /** Start along the main axis, relative to the line's box. */
  top: number;
  size: number;
  cells: RenderedCell[];
}

/** A section's box: its header line and the body lines currently mounted. */
export interface RenderedGroup {
  key: string;
  top: number;
  size: number;
  head: RenderedLine | null;
  lines: RenderedLine[];
}
