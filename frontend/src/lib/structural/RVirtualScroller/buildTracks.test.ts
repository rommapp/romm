import { describe, expect, it } from "vitest";
import { buildTracks } from "./buildTracks";
import { EMPTY_BOUNDS, type OffsetShift } from "./types";
import { useTracks } from "./useTracks";

const items = [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }];

function tracksFor(offsetShift?: OffsetShift) {
  return useTracks({
    items: () => items,
    getItemThicknessPx: (_, i) => (i + 1) * 10,
    offsetShift: () => offsetShift,
  });
}

describe("buildTracks", () => {
  it("draws one track per item in the bounds, keyed by getItemKey", () => {
    const rendered = buildTracks(tracksFor(), items, (item) => item.id, {
      first: 0,
      last: 3,
    });

    expect(rendered).toEqual([
      { key: "a", startPx: 0, cells: [{ item: items[0], index: 0, key: "a" }] },
      {
        key: "b",
        startPx: 10,
        cells: [{ item: items[1], index: 1, key: "b" }],
      },
      {
        key: "c",
        startPx: 30,
        cells: [{ item: items[2], index: 2, key: "c" }],
      },
      {
        key: "d",
        startPx: 60,
        cells: [{ item: items[3], index: 3, key: "d" }],
      },
    ]);
  });

  it("keys by index without getItemKey", () => {
    const rendered = buildTracks(tracksFor(), items, undefined, {
      first: 1,
      last: 2,
    });

    expect(rendered.map((track) => track.key)).toEqual([1, 2]);
    expect(
      rendered.map((track) => track.cells.map((cell) => cell.key)),
    ).toEqual([[1], [2]]);
  });

  it("draws only the tracks inside the bounds, with their own indexes", () => {
    const rendered = buildTracks(tracksFor(), items, (item) => item.id, {
      first: 2,
      last: 3,
    });

    expect(rendered.map((track) => track.startPx)).toEqual([30, 60]);
    expect(
      rendered.map((track) => track.cells.map((cell) => cell.index)),
    ).toEqual([[2], [3]]);
  });

  it("draws nothing for empty bounds", () => {
    expect(
      buildTracks(tracksFor(), items, (item) => item.id, EMPTY_BOUNDS),
    ).toEqual([]);
  });

  it("applies the offset shift to the tracks after its fromIndex", () => {
    const rendered = buildTracks(
      tracksFor({ fromIndex: 1, px: -5 }),
      items,
      (item) => item.id,
      { first: 0, last: 3 },
    );

    expect(rendered.map((track) => track.startPx)).toEqual([0, 10, 25, 55]);
  });
});
