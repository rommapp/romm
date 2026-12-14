import { afterEach, describe, expect, it } from "vitest";
import { arrowInlineStep, inlineSign, isRtl } from "@/utils/direction";

describe("direction", () => {
  afterEach(() => {
    document.documentElement.dir = "ltr";
  });

  it("follows the root direction", () => {
    expect(isRtl()).toBe(false);
    expect(inlineSign()).toBe(1);

    document.documentElement.dir = "rtl";
    expect(isRtl()).toBe(true);
    expect(inlineSign()).toBe(-1);
  });

  it("respects an element that opts back into ltr", () => {
    document.documentElement.dir = "rtl";
    const el = document.createElement("div");
    el.dir = "ltr";
    document.body.append(el);
    expect(isRtl(el)).toBe(false);
    el.remove();
  });

  it("maps arrow keys onto reading order", () => {
    expect(arrowInlineStep("ArrowRight")).toBe(1);
    expect(arrowInlineStep("ArrowLeft")).toBe(-1);
    expect(arrowInlineStep("ArrowUp")).toBe(0);

    document.documentElement.dir = "rtl";
    expect(arrowInlineStep("ArrowRight")).toBe(-1);
    expect(arrowInlineStep("ArrowLeft")).toBe(1);
  });
});
