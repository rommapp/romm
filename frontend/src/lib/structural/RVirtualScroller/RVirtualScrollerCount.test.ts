import { describe, expect, it } from "vitest";
import {
  COUNT_MAX,
  COUNT_STEPS,
  countAt,
  positionOf,
} from "./RVirtualScrollerCount.story.vue";

describe("countAt", () => {
  it("spans 0 to the max", () => {
    const ends = [countAt(0), countAt(COUNT_STEPS)];

    expect(ends).toEqual([0, COUNT_MAX]);
  });

  it("gives each count from 1 to 9 at least 20 steps", () => {
    const counts = Array.from({ length: COUNT_STEPS + 1 }, (_, p) =>
      countAt(p),
    );
    const stretch = (n: number) => counts.filter((c) => c === n).length;

    const widths = Array.from({ length: 9 }, (_, i) => stretch(i + 1));

    expect(Math.min(...widths)).toBeGreaterThanOrEqual(20);
  });

  it("gives each decade above 10 the same share, to a step", () => {
    const marks = [10, 100, 1_000, 10_000, 100_000].map((n) => positionOf(n));

    const shares = marks.slice(1).map((p, i) => p - marks[i]!);

    expect(Math.max(...shares) - Math.min(...shares)).toBeLessThanOrEqual(1);
  });

  it("snaps counts of 100 and over to two significant figures", () => {
    const counts = Array.from({ length: COUNT_STEPS + 1 }, (_, p) =>
      countAt(p),
    ).filter((n) => n >= 100);

    const unsnapped = counts.filter(
      (n) => n % 10 ** (Math.floor(Math.log10(n)) - 1) !== 0,
    );

    expect(unsnapped).toEqual([]);
  });

  it("never goes down as the slider goes up", () => {
    const counts = Array.from({ length: COUNT_STEPS + 1 }, (_, p) =>
      countAt(p),
    );

    const drops = counts.filter((n, p) => p > 0 && n < counts[p - 1]!);

    expect(drops).toEqual([]);
  });
});

describe("positionOf", () => {
  it("round-trips the counts a story starts with", () => {
    const starts = [0, 1, 2, 3, 10, 200, 1_000, 10_000, 100_000];

    const back = starts.map((n) => countAt(positionOf(n)));

    expect(back).toEqual(starts);
  });

  it("puts 10 a quarter of the way along", () => {
    const share = positionOf(10) / COUNT_STEPS;

    expect(share).toBe(0.25);
  });
});
