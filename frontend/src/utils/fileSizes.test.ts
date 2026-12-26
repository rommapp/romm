import { describe, expect, it } from "vitest";
import { SIZE_UNITS, fromBytes, toBytes, unitForBytes } from "./fileSizes";

describe("fileSizes", () => {
  it("shows back the number that was typed", () => {
    for (const unit of SIZE_UNITS) {
      for (const value of [0, 0.5, 1.1, 949, 4096]) {
        expect(fromBytes(toBytes(value, unit), unit)).toBeCloseTo(value, 2);
      }
    }
    expect(fromBytes(toBytes(1.1, "MB"), "MB")).toBe(1.1);
  });

  it("picks the largest unit that keeps the number at 1 or more", () => {
    expect(unitForBytes(40 * 1024)).toBe("KB");
    expect(unitForBytes(949 * 1024 ** 2)).toBe("MB");
    expect(unitForBytes(1024 ** 3)).toBe("GB");
    expect(unitForBytes(2 * 1024 ** 4)).toBe("GB");
    expect(unitForBytes(12)).toBe("KB");
    expect(unitForBytes(null)).toBe("MB");
  });
});
