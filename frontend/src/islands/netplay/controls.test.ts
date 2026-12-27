import { afterEach, describe, expect, it } from "vitest";
import { ControlReader, controlsFor } from "./controls";

const NO_PADS = () => [];
const KEY = "ejs-7-fceumm-Game-settings";

function gamepad(pressed: number[], axes: number[] = [0, 0, 0, 0]) {
  return {
    connected: true,
    axes,
    buttons: Array.from({ length: 17 }, (_, i) => ({
      pressed: pressed.includes(i),
    })),
  } as unknown as Gamepad;
}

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

describe("ControlReader", () => {
  it("reads mapped keys and leaves the rest to the page", () => {
    const reader = new ControlReader(controlsFor(7, null), false, NO_PADS);
    expect(reader.press(90)).toBe(true); // z
    expect(reader.press(38)).toBe(true); // up
    expect(reader.press(27)).toBe(false); // escape
    expect(reader.read().buttons).toBe((1 << 8) | (1 << 4));
    reader.release(90);
    expect(reader.read().buttons).toBe(1 << 4);
    reader.reset();
    expect(reader.read()).toEqual({ buttons: 0, sticks: 0 });
  });

  it("tells which keys the game uses, modifiers included", () => {
    const reader = new ControlReader({ 8: { value: "ctrl" } }, false, NO_PADS);
    expect(reader.uses(17)).toBe(true);
    expect(reader.uses(18)).toBe(false);
    expect(reader.press(17)).toBe(true);
    expect(reader.read().buttons).toBe(1 << 8);
  });

  it("reads a pad, its stick steering a console that has none", () => {
    const pads = [gamepad([0, 9], [-1, 0, 0, 0])];
    const flat = new ControlReader(controlsFor(7, null), false, () => pads);
    expect(flat.read().buttons).toBe((1 << 8) | (1 << 3) | (1 << 6));
    const analog = new ControlReader(controlsFor(7, null), true, () => pads);
    expect(analog.read()).toEqual({
      buttons: (1 << 8) | (1 << 3),
      sticks: 0x81,
    });
  });

  it("ignores a stick that rests a little off its middle", () => {
    const pads = [gamepad([], [0.08, -0.05, 0, 0])];
    const reader = new ControlReader(controlsFor(7, null), true, () => pads);
    expect(reader.read().sticks).toBe(0);
  });

  it("adds what the touch controls hold", () => {
    const reader = new ControlReader(controlsFor(7, null), true, NO_PADS);
    Object.assign(reader.touch, { buttons: 1, x: 0.5, ry: -1 });
    expect(reader.read()).toEqual({ buttons: 1, sticks: 0x81000040 });
  });
});
