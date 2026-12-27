import { afterEach, describe, expect, it } from "vitest";
import { controlsFor } from "./controls";

const KEY = "ejs-7-fceumm-Game-settings";

afterEach(() => localStorage.clear());

describe("controlsFor", () => {
  it("prefers what the player set inside EmulatorJS, then the instance's", () => {
    const configured = { 0: { 0: { value: "p", value2: "BUTTON_1" } } };
    expect(controlsFor(7, configured)[0]).toEqual({
      value: "p",
      value2: "BUTTON_1",
    });
    localStorage.setItem(
      KEY,
      JSON.stringify({ controlSettings: { 0: { 0: { value: 81 } } } }),
    );
    expect(controlsFor(7, configured)[0]).toEqual({ value: 81 });
    expect(controlsFor(77, configured)[0]).toEqual({
      value: "p",
      value2: "BUTTON_1",
    });
  });

  it("falls back to EmulatorJS's defaults, past settings it cannot read", () => {
    localStorage.setItem(KEY, "{");
    expect(controlsFor(7, null)[3]).toEqual({
      value: "enter",
      value2: "START",
    });
  });
});
