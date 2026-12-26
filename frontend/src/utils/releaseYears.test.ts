import { describe, expect, it } from "vitest";
import { decadeOfRange, listDecades, parseYear } from "./releaseYears";

describe("parseYear", () => {
  it("reads a four-digit year", () => {
    expect(parseYear("1995")).toBe(1995);
  });

  it.each(["", "199", "0000", "19955", "-199", "1e10", "19.5"])(
    "rejects %j",
    (raw) => {
      expect(parseYear(raw)).toBeNull();
    },
  );
});

describe("listDecades", () => {
  it("runs from the current decade back to the 1960s", () => {
    expect(listDecades(1995)).toEqual([1990, 1980, 1970, 1960]);
  });

  it("starts a new decade in its first year", () => {
    expect(listDecades(2030)[0]).toBe(2030);
  });
});

describe("decadeOfRange", () => {
  it("names the decade a range covers exactly", () => {
    expect(decadeOfRange(1990, 1999)).toBe(1990);
  });

  it.each([
    [1990, 1998],
    [1991, 2000],
    [1990, null],
    [null, 1999],
    [null, null],
  ])("is null for %s to %s", (min, max) => {
    expect(decadeOfRange(min, max)).toBeNull();
  });
});
