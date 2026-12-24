import { describe, expect, it } from "vitest";
import { type ScrollAlignInput, scrollAlignTarget } from "./scrollAlign";

const view: Omit<ScrollAlignInput, "block"> = {
  itemStart: 1000,
  itemEnd: 1100,
  scroll: 300,
  extent: 500,
  padStart: 40,
  padEnd: 20,
};

describe("scrollAlignTarget", () => {
  it("puts the item at each edge or the middle of the padded view", () => {
    const start = scrollAlignTarget({ ...view, block: "start" });
    const center = scrollAlignTarget({ ...view, block: "center" });
    const end = scrollAlignTarget({ ...view, block: "end" });

    expect([start, center, end]).toEqual([960, 790, 620]);
  });

  it("scrolls nearest only as far as the item needs", () => {
    const below = scrollAlignTarget({ ...view, block: "nearest" });
    const above = scrollAlignTarget({
      ...view,
      block: "nearest",
      scroll: 1200,
    });
    const inside = scrollAlignTarget({
      ...view,
      block: "nearest",
      scroll: 800,
    });

    expect([below, above, inside]).toEqual([620, 960, null]);
  });

  it("leaves nearest alone when the item already covers the viewport", () => {
    const target = scrollAlignTarget({
      block: "nearest",
      itemStart: 0,
      itemEnd: 1000,
      scroll: 300,
      extent: 500,
      padStart: 0,
      padEnd: 0,
    });

    expect(target).toBeNull();
  });

  it("never aims before the top of the list", () => {
    const target = scrollAlignTarget({
      ...view,
      block: "center",
      itemStart: 0,
      itemEnd: 100,
    });

    expect(target).toBe(0);
  });
});
