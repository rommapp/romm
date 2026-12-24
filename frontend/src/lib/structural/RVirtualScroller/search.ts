import type { SearchStep } from "./types";

// The two binary searches that turn a scroll offset into a line. Both read the
// offset table through an accessor, so they cost O(log n) probes whatever the
// list's length. `onStep` sees each probe (the Anatomy story replays them).

type OnStep = (step: SearchStep) => void;

/** The first line whose end is past `start`: the line at the top edge. */
export function findFirstLine(
  lineCount: number,
  endOf: (line: number) => number,
  start: number,
  onStep?: OnStep,
): number {
  let lo = 0;
  let hi = lineCount - 1;
  if (hi < 0) return 0;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const probe = endOf(mid);
    const goesRight = !(probe > start);
    onStep?.({ lo, hi, mid, probe, goesRight });
    if (goesRight) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** The last line that starts before `end`: the line at the bottom edge. */
export function findLastLine(
  lineCount: number,
  startOf: (line: number) => number,
  end: number,
  onStep?: OnStep,
): number {
  let lo = 0;
  let hi = lineCount - 1;
  if (hi < 0) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1; // bias up to terminate
    const probe = startOf(mid);
    const goesRight = probe < end;
    onStep?.({ lo, hi, mid, probe, goesRight });
    if (goesRight) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}
