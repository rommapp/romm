import { describe, expect, it } from "vitest";
import { itemIndexAtPosition } from "./index";
import type { GalleryItem } from "./types";

function row(key: string, startPosition: number, endPosition: number) {
  return {
    kind: "row",
    key,
    startPosition,
    endPosition,
    letters: [],
  } satisfies GalleryItem;
}

describe("itemIndexAtPosition", () => {
  const header: GalleryItem = {
    kind: "letter-header",
    key: "lh-a",
    letter: "a",
  };

  it("finds the row holding a position", () => {
    const items = [header, row("row-0", 0, 4), row("row-4", 4, 8)];
    expect(itemIndexAtPosition(items, 5)).toBe(2);
  });

  it("follows a position into its new row after a re-pack", () => {
    const repacked = [header, row("row-0", 0, 3), row("row-3", 3, 6)];
    expect(itemIndexAtPosition(repacked, 5)).toBe(2);
    expect(itemIndexAtPosition(repacked, 2)).toBe(1);
  });

  it("finds a list row by its position", () => {
    const items: GalleryItem[] = [
      { kind: "list-row", key: "lr-0", position: 0, letter: "a" },
      { kind: "list-row", key: "lr-1", position: 1, letter: "a" },
    ];
    expect(itemIndexAtPosition(items, 1)).toBe(1);
  });

  it("returns -1 for a position no item holds", () => {
    expect(itemIndexAtPosition([header, row("row-0", 0, 4)], 9)).toBe(-1);
  });
});
