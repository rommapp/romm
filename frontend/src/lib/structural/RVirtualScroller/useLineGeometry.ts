import { type ComputedRef, computed } from "vue";
import {
  buildSectionLayout,
  lineOfItem,
  type SectionLayout,
} from "./sectionLayout";
import type { ItemSize, OffsetShift, ScrollSection } from "./types";

export interface LineGeometryOptions {
  items: () => readonly unknown[];
  sections: () => readonly ScrollSection[] | undefined;
  /** Already sanitised: a whole number, at least 1. */
  perLine: () => number;
  /** Already sanitised: not negative. */
  mainGap: () => number;
  size: () => ItemSize;
  offsetShift: () => OffsetShift | undefined;
}

/** Where every line sits along the main axis. */
export interface LineGeometry {
  sectionLayout: ComputedRef<SectionLayout | null>;
  lineCount: ComputedRef<number>;
  totalSize: ComputedRef<number>;
  /** First item of line `l`; `lineCount` gives the item count. */
  lineFirstItem: (l: number) => number;
  lineOfItem: (index: number) => number;
  /** Start of line `l`, with the transient shift folded in. */
  lineTop: (l: number) => number;
  /** End of line `l`: where the next one starts, minus the gap between them. */
  lineEnd: (l: number) => number;
  lineSize: (l: number) => number;
}

function sanitize(size: number): number {
  return Number.isFinite(size) && size > 0 ? size : 0;
}

/** The line table: which items each line holds, and the offset of each line.
 *  A numeric size makes both arithmetic. A function builds a prefix-sum table
 *  once per `items` change, which a scroll then only reads. */
export function useLineGeometry(options: LineGeometryOptions): LineGeometry {
  const sectionLayout = computed(() =>
    buildSectionLayout(
      options.sections(),
      options.items().length,
      options.perLine(),
    ),
  );

  const lineCount = computed(() =>
    sectionLayout.value
      ? sectionLayout.value.firstItem.length - 1
      : Math.ceil(options.items().length / options.perLine()),
  );

  function lineFirstItem(l: number): number {
    const layout = sectionLayout.value;
    return layout
      ? layout.firstItem[l]!
      : Math.min(options.items().length, l * options.perLine());
  }

  // Set when every item has the same size: positions are arithmetic and there
  // is no table to build.
  const fixedSize = computed<number | null>(() => {
    const size = options.size();
    return typeof size === "number" ? sanitize(size) : null;
  });

  // lineStarts[l] = main-axis start of line l, including the gaps before it.
  // One longer than the lines, so the end of line l is lineStarts[l + 1] minus
  // a gap. A line is as big as its biggest cell.
  const lineStarts = computed<number[]>(() => {
    const size = options.size();
    if (typeof size === "number") return [];
    const items = options.items();
    const lines = lineCount.value;
    const gap = options.mainGap();
    const out = new Array<number>(lines + 1);
    out[0] = 0;
    for (let l = 0; l < lines; l++) {
      let biggest = 0;
      const end = lineFirstItem(l + 1);
      for (let i = lineFirstItem(l); i < end; i++) {
        biggest = Math.max(biggest, sanitize(size(items[i], i)));
      }
      out[l + 1] = out[l]! + biggest + gap;
    }
    return out;
  });

  function lineStart(l: number): number {
    const fixed = fixedSize.value;
    return fixed !== null
      ? l * (fixed + options.mainGap())
      : lineStarts.value[l]!;
  }

  const lineOf = (index: number) =>
    lineOfItem(sectionLayout.value, options.perLine(), index);

  // The shift never reorders the lines: it only ever pulls the lines below a
  // growing one back towards it, by less than that line has already grown.
  function lineTop(l: number): number {
    const shift = options.offsetShift();
    const shiftLine = shift ? lineOf(shift.fromIndex) : 0;
    return lineStart(l) + (shift && l > shiftLine ? shift.px : 0);
  }

  const lineEnd = (l: number) => lineTop(l + 1) - options.mainGap();
  const lineSize = (l: number) =>
    lineStart(l + 1) - lineStart(l) - options.mainGap();

  const totalSize = computed(() =>
    lineCount.value === 0 ? 0 : lineEnd(lineCount.value - 1),
  );

  return {
    sectionLayout,
    lineCount,
    totalSize,
    lineFirstItem,
    lineOfItem: lineOf,
    lineTop,
    lineEnd,
    lineSize,
  };
}
