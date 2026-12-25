import { describe, expect, it } from "vitest";
import {
  binarySearchFirstTrackIndex,
  binarySearchLastTrackIndex,
} from "./useTrackWindows";

function tracksOf(thicknessesPx: number[]) {
  const trackStartPx = (track: number) =>
    thicknessesPx.slice(0, track).reduce((sum, px) => sum + px, 0);
  return {
    count: thicknessesPx.length,
    trackStartPx,
    trackEndPx: (track: number) => trackStartPx(track + 1),
  };
}

const even = tracksOf([100, 100, 100, 100, 100]);
const gaps = tracksOf([100, 0, 0, 100, 100]);
const empty = tracksOf([]);

describe("binarySearchFirstTrackIndex", () => {
  it("returns 0 for an empty list", () => {
    expect(binarySearchFirstTrackIndex(empty.count, empty.trackEndPx, 0)).toBe(
      0,
    );
    expect(
      binarySearchFirstTrackIndex(empty.count, empty.trackEndPx, 250),
    ).toBe(0);
  });

  it("returns the track that contains the start", () => {
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 0)).toBe(0);
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 250)).toBe(
      2,
    );
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 499)).toBe(
      4,
    );
  });

  it("moves to the next track when the start equals a track's end", () => {
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 100)).toBe(
      1,
    );
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 300)).toBe(
      3,
    );
  });

  it("skips zero-thickness tracks that end at the start", () => {
    expect(binarySearchFirstTrackIndex(gaps.count, gaps.trackEndPx, 100)).toBe(
      3,
    );
    expect(binarySearchFirstTrackIndex(gaps.count, gaps.trackEndPx, 99)).toBe(
      0,
    );
  });

  it("returns the last track for a start past the end of the list", () => {
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, 500)).toBe(
      4,
    );
    expect(
      binarySearchFirstTrackIndex(even.count, even.trackEndPx, 10_000),
    ).toBe(4);
  });

  it("returns the first track for a start before 0", () => {
    expect(binarySearchFirstTrackIndex(even.count, even.trackEndPx, -50)).toBe(
      0,
    );
  });
});

describe("binarySearchLastTrackIndex", () => {
  it("returns -1 for an empty list", () => {
    expect(binarySearchLastTrackIndex(empty.count, empty.trackStartPx, 0)).toBe(
      -1,
    );
    expect(
      binarySearchLastTrackIndex(empty.count, empty.trackStartPx, 250),
    ).toBe(-1);
  });

  it("returns the track that contains the end", () => {
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, 250)).toBe(
      2,
    );
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, 1)).toBe(
      0,
    );
  });

  it("leaves out a track that starts exactly at the end", () => {
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, 300)).toBe(
      2,
    );
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, 100)).toBe(
      0,
    );
  });

  it("leaves out zero-thickness tracks that start at the end", () => {
    expect(binarySearchLastTrackIndex(gaps.count, gaps.trackStartPx, 100)).toBe(
      0,
    );
    expect(binarySearchLastTrackIndex(gaps.count, gaps.trackStartPx, 101)).toBe(
      3,
    );
  });

  it("returns the last track for an end past the end of the list", () => {
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, 500)).toBe(
      4,
    );
    expect(
      binarySearchLastTrackIndex(even.count, even.trackStartPx, 10_000),
    ).toBe(4);
  });

  it("returns the first track for an end before 0", () => {
    expect(binarySearchLastTrackIndex(even.count, even.trackStartPx, -50)).toBe(
      0,
    );
  });
});
