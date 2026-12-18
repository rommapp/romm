import type { ScrollSection } from "./types";

/** A run of lines that share one box: a section, or the headerless lead-in. */
export interface Segment {
  /** Index in the `sections` prop, or -1 for the lead-in. */
  section: number;
  headed: boolean;
  firstLine: number;
  lastLine: number;
}

/** The line table of a list with sections. Without sections there is none:
 *  line `l` simply holds items `l * perLine` onwards. */
export interface SectionLayout {
  segments: Segment[];
  /** First item of each line, plus the item count at the end. */
  firstItem: number[];
  segmentOfLine: number[];
}

/** Lines for `itemCount` items: each section's header gets a line of its own,
 *  and its body restarts `perLine`. Starts that are out of order, repeated or
 *  out of range are skipped. */
export function buildSectionLayout(
  sections: readonly ScrollSection[] | undefined,
  itemCount: number,
  perLine: number,
): SectionLayout | null {
  if (!sections || sections.length === 0) return null;
  const segments: Segment[] = [];
  const firstItem: number[] = [];
  const segmentOfLine: number[] = [];

  const addSegment = (
    section: number,
    start: number,
    end: number,
    headed: boolean,
  ) => {
    const segment = segments.length;
    const firstLine = firstItem.length;
    let at = start;
    if (headed) {
      firstItem.push(at);
      segmentOfLine.push(segment);
      at += 1;
    }
    for (; at < end; at += perLine) {
      firstItem.push(at);
      segmentOfLine.push(segment);
    }
    segments.push({
      section,
      headed,
      firstLine,
      lastLine: firstItem.length - 1,
    });
  };

  const valid: { section: number; start: number }[] = [];
  let previous = -1;
  sections.forEach(({ start }, section) => {
    if (!Number.isInteger(start) || start <= previous || start >= itemCount) {
      return;
    }
    valid.push({ section, start });
    previous = start;
  });

  const leadEnd = valid[0]?.start ?? itemCount;
  if (leadEnd > 0) addSegment(-1, 0, leadEnd, false);
  valid.forEach(({ section, start }, i) => {
    addSegment(section, start, valid[i + 1]?.start ?? itemCount, true);
  });
  firstItem.push(itemCount);
  return { segments, firstItem, segmentOfLine };
}

/** The line holding `index`. */
export function lineOfItem(
  layout: SectionLayout | null,
  perLine: number,
  index: number,
): number {
  if (!layout) return Math.floor(index / perLine);
  let lo = 0;
  let hi = layout.firstItem.length - 2;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (layout.firstItem[mid]! <= index) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** The segment that owns line `line`. */
export function segmentAt(layout: SectionLayout, line: number): Segment {
  return layout.segments[layout.segmentOfLine[line]!]!;
}
