import { type Ref, computed } from "vue";
import { findFirstLine, findLastLine } from "./search";
import { type Segment, segmentAt } from "./sectionLayout";
import { EMPTY_RANGE, type ItemRange, type LineRange } from "./types";
import type { LineGeometry } from "./useLineGeometry";

export interface ViewportRangeOptions {
  geometry: LineGeometry;
  itemCount: () => number;
  /** The viewport's start in scroll content, and its main-axis size. */
  scrollTop: Readonly<Ref<number>>;
  containerExtent: Readonly<Ref<number>>;
  /** Where the list starts inside the scroll content. */
  innerOffsetTop: Readonly<Ref<number>>;
  topInset: () => number;
  bottomInset: () => number;
  overscanLines: () => number;
}

/** What is on screen, in lines and in items: the viewport, the part of it no
 *  inset or pinned header covers, and the lines to keep mounted. */
export function useViewportRanges(options: ViewportRangeOptions) {
  const { geometry } = options;
  const { lineCount, totalSize, lineTop, lineEnd, lineSize } = geometry;

  const topInset = () => Math.max(0, options.topInset());
  const bottomInset = () => Math.max(0, options.bottomInset());

  // The viewport start in inner-relative coordinates: subtract whatever space
  // the prepend and sticky bands take above the inner.
  const viewStart = computed(
    () => options.scrollTop.value - options.innerOffsetTop.value,
  );

  const firstLineAt = (offset: number) =>
    findFirstLine(lineCount.value, lineEnd, offset);
  const lastLineBefore = (offset: number) =>
    findLastLine(lineCount.value, lineTop, offset);

  function linesInBand(start: number, extent: number): LineRange {
    // The list is empty, the band has no extent, or the list lies outside it.
    if (
      options.itemCount() === 0 ||
      extent <= 0 ||
      start + extent <= 0 ||
      start >= totalSize.value
    ) {
      return EMPTY_RANGE;
    }
    const first = firstLineAt(Math.max(0, start));
    const last = lastLineBefore(start + extent);
    return first > last ? EMPTY_RANGE : { first, last };
  }

  /** The items in lines `first` to `last`. */
  function itemsOfLines(lines: LineRange): ItemRange {
    if (lines.last < lines.first) return EMPTY_RANGE;
    return {
      first: geometry.lineFirstItem(lines.first),
      last: geometry.lineFirstItem(lines.last + 1) - 1,
    };
  }

  // The section whose header holds the pinned position: the top inset below
  // the viewport start.
  const pinPosition = computed(() => Math.max(0, viewStart.value + topInset()));

  const activeSegment = computed<Segment | null>(() => {
    const layout = geometry.sectionLayout.value;
    if (!layout || lineCount.value === 0) return null;
    return segmentAt(layout, firstLineAt(pinPosition.value));
  });

  const activeSection = computed(() => activeSegment.value?.section ?? -1);

  // The pinned header's footprint: its full size, less what the next section's
  // box has already pushed out of the section's end.
  const pinnedCover = computed(() => {
    const segment = activeSegment.value;
    if (!segment?.headed) return 0;
    const at = pinPosition.value;
    if (lineTop(segment.firstLine) >= at) return 0;
    return Math.max(
      0,
      Math.min(lineSize(segment.firstLine), lineEnd(segment.lastLine) - at),
    );
  });

  const viewportLines = computed(() =>
    linesInBand(viewStart.value, options.containerExtent.value),
  );

  const visibleLines = computed(() => {
    const top = topInset() + pinnedCover.value;
    const bottom = bottomInset();
    if (top === 0 && bottom === 0) return viewportLines.value;
    return linesInBand(
      viewStart.value + top,
      options.containerExtent.value - top - bottom,
    );
  });

  const renderedLines = computed<LineRange>(() => {
    const v = viewportLines.value;
    if (v.last < v.first) return EMPTY_RANGE;
    const overscanLines = Math.max(0, options.overscanLines());
    return {
      first: Math.max(0, v.first - overscanLines),
      last: Math.min(lineCount.value - 1, v.last + overscanLines),
    };
  });

  return {
    activeSegment,
    activeSection,
    renderedLines,
    renderedRange: computed(() => itemsOfLines(renderedLines.value)),
    viewportRange: computed(() => itemsOfLines(viewportLines.value)),
    visibleRange: computed(() => itemsOfLines(visibleLines.value)),
  };
}
