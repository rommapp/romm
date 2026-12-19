import { beforeEach, describe, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import { useScrollGlide } from "./useScrollGlide";

describe("useScrollGlide", () => {
  let frames: FrameRequestCallback[];

  beforeEach(() => {
    frames = [];
    vi.spyOn(performance, "now").mockReturnValue(0);
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
      frames.push(callback),
    );
    vi.stubGlobal("cancelAnimationFrame", () => {
      frames = [];
    });
  });

  const runFrame = (now: number) => {
    const next = frames.shift();
    next?.(now);
  };

  it("moves in a straight line over its duration", () => {
    const written: number[] = [];
    const scope = effectScope();
    const glide = scope.run(() =>
      useScrollGlide(
        () => 100,
        (offset) => written.push(offset),
      ),
    );

    glide?.glide(500, 200);
    runFrame(50);
    runFrame(100);
    runFrame(200);

    expect(written).toEqual([200, 300, 500]);
    expect(frames).toHaveLength(0);
    scope.stop();
  });

  it("stops when asked", () => {
    const written: number[] = [];
    const scope = effectScope();
    const glide = scope.run(() =>
      useScrollGlide(
        () => 0,
        (offset) => written.push(offset),
      ),
    );

    glide?.glide(100, 100);
    glide?.stop();
    runFrame(50);

    expect(written).toEqual([]);
    scope.stop();
  });
});
