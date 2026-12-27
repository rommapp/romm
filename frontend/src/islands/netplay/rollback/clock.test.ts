import { describe, expect, it } from "vitest";
import { FrameClock } from "./clock";

/** Frames run over `seconds` on a display of `hz`. */
function count(fps: number, hz: number, seconds: number, skew = 0) {
  const clock = new FrameClock(fps);
  let frames = 0;
  for (let i = 0; i < hz * seconds; i++) {
    frames += clock.frames((i * 1000) / hz, skew);
  }
  return frames;
}

describe("FrameClock", () => {
  it.each([60, 75, 144, 240])("runs at the game's rate on %i Hz", (hz) => {
    expect(Math.abs(count(60.0988, hz, 10) - 601)).toBeLessThanOrEqual(1);
  });

  it("slows a side that is ahead and speeds up one that trails", () => {
    expect(count(60, 144, 10, 2)).toBeLessThan(592);
    expect(count(60, 144, 10, -2)).toBeGreaterThan(608);
    expect(count(60, 144, 10, 50)).toBeGreaterThan(580);
  });

  it("keeps the game's rate while the peers are level", () => {
    expect(count(60, 144, 60, -0.45)).toBe(count(60, 144, 60));
  });

  it("does not run a burst of frames after a pause", () => {
    const clock = new FrameClock(60);
    clock.frames(0);
    expect(clock.frames(5000)).toBe(1);
  });
});
