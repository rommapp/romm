import { describe, expect, it } from "vitest";
import { pack, unpack } from "./pack";

const state = Uint8Array.from({ length: 300_000 }, (_, i) =>
  i % 7 ? 0 : (i * 31) & 0xff,
);

describe("pack", () => {
  it("gives back the same bytes from fewer", async () => {
    const packed = await pack(state);
    expect(packed.length).toBeLessThan(state.length / 4);
    expect(await unpack(packed, state.length)).toEqual(state);
  });

  it.each([
    ["more", state.length - 1],
    ["less", state.length + 1],
  ])("refuses bytes that hold %s than announced", async (_, size) => {
    await expect(unpack(await pack(state), size)).rejects.toThrow("size");
  });

  it("refuses bytes that are no packed state", async () => {
    await expect(unpack(new Uint8Array(64).fill(0xff), 64)).rejects.toThrow();
  });
});
