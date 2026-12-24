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

export interface ScrollToIndexOptions extends Pick<
  ScrollIntoViewOptions,
  "behavior" | "block" | "inline"
> {
  /** With smooth behavior, first jump to within this many screens of the
   *  target, so a long move animates only its last stretch. */
  jumpBeyond?: number | undefined;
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
  line: number;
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
