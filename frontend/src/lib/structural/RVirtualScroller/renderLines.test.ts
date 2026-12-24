import { describe, expect, it } from "vitest";
import { mountedLines } from "./renderLines";

describe("mountedLines", () => {
  const window = { first: 2, last: 4 };

  it("mounts the window alone when nothing is kept", () => {
    const lines = mountedLines(window, [], 10);

    expect(lines).toEqual([2, 3, 4]);
  });

  it("puts kept lines in line order around the window", () => {
    const lines = mountedLines(window, [8, 0], 10);

    expect(lines).toEqual([0, 2, 3, 4, 8]);
  });

  it("mounts a kept line inside the window once", () => {
    const lines = mountedLines(window, [3], 10);

    expect(lines).toEqual([2, 3, 4]);
  });

  it("drops kept lines the list no longer has", () => {
    const lines = mountedLines(window, [-1, 10], 10);

    expect(lines).toEqual([2, 3, 4]);
  });

  it("mounts a kept line with an empty window", () => {
    const lines = mountedLines({ first: 0, last: -1 }, [5], 10);

    expect(lines).toEqual([5]);
  });
});
