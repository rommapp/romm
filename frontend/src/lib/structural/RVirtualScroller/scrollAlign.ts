export interface ScrollAlignInput {
  readonly block: ScrollLogicalPosition;
  readonly itemStart: number;
  readonly itemEnd: number;
  readonly scroll: number;
  readonly extent: number;
  readonly padStart: number;
  readonly padEnd: number;
}

export function scrollAlignTarget({
  block,
  itemStart,
  itemEnd,
  scroll,
  extent,
  padStart,
  padEnd,
}: ScrollAlignInput): number | null {
  const toStart = itemStart - padStart;
  const toEnd = itemEnd - (extent - padEnd);
  switch (block) {
    case "start":
      return Math.max(0, toStart);
    case "end":
      return Math.max(0, toEnd);
    case "center":
      return Math.max(0, (toStart + toEnd) / 2);
    case "nearest":
      if (toStart <= scroll && toEnd >= scroll) return null;
      if (toStart < scroll) return Math.max(0, toStart);
      if (toEnd > scroll) return Math.max(0, Math.min(toStart, toEnd));
      return null;
  }
}
