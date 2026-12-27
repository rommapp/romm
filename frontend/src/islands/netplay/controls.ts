import type { EjsControlsButton } from "@/__generated__";
import { PAD } from "./pads";
import type { PadInput } from "./rollback/protocol";

export type ControlMap = Record<
  number,
  { value?: string | number; value2?: string | number }
>;

// EmulatorJS's own defaults, by libretro button: 0 to 15 as the joypad bits, then the sticks.
const DEFAULT_CONTROLS: ControlMap = {
  0: { value: "x", value2: "BUTTON_2" },
  1: { value: "s", value2: "BUTTON_4" },
  2: { value: "v", value2: "SELECT" },
  3: { value: "enter", value2: "START" },
  4: { value: "up arrow", value2: "DPAD_UP" },
  5: { value: "down arrow", value2: "DPAD_DOWN" },
  6: { value: "left arrow", value2: "DPAD_LEFT" },
  7: { value: "right arrow", value2: "DPAD_RIGHT" },
  8: { value: "z", value2: "BUTTON_1" },
  9: { value: "a", value2: "BUTTON_3" },
  10: { value: "q", value2: "LEFT_TOP_SHOULDER" },
  11: { value: "e", value2: "RIGHT_TOP_SHOULDER" },
  12: { value: "tab", value2: "LEFT_BOTTOM_SHOULDER" },
  13: { value: "r", value2: "RIGHT_BOTTOM_SHOULDER" },
  14: { value2: "LEFT_STICK" },
  15: { value2: "RIGHT_STICK" },
  16: { value: "h", value2: "LEFT_STICK_X:+1" },
  17: { value: "f", value2: "LEFT_STICK_X:-1" },
  18: { value: "g", value2: "LEFT_STICK_Y:+1" },
  19: { value: "t", value2: "LEFT_STICK_Y:-1" },
  20: { value: "l", value2: "RIGHT_STICK_X:+1" },
  21: { value: "j", value2: "RIGHT_STICK_X:-1" },
  22: { value: "k", value2: "RIGHT_STICK_Y:+1" },
  23: { value: "i", value2: "RIGHT_STICK_Y:-1" },
};

const KEY_CODES: Record<string, number> = {
  backspace: 8,
  tab: 9,
  enter: 13,
  shift: 16,
  ctrl: 17,
  alt: 18,
  "pause/break": 19,
  "caps lock": 20,
  escape: 27,
  space: 32,
  "page up": 33,
  "page down": 34,
  end: 35,
  home: 36,
  "left arrow": 37,
  "up arrow": 38,
  "right arrow": 39,
  "down arrow": 40,
  insert: 45,
  delete: 46,
  multiply: 106,
  add: 107,
  subtract: 109,
  "decimal point": 110,
  divide: 111,
  "num lock": 144,
  "scroll lock": 145,
  "semi-colon": 186,
  "equal sign": 187,
  comma: 188,
  dash: 189,
  period: 190,
  "forward slash": 191,
  "grave accent": 192,
  "open bracket": 219,
  "back slash": 220,
  "close braket": 221,
  "single quote": 222,
};
for (let i = 0; i < 10; i++) {
  KEY_CODES[String(i)] = 48 + i;
  KEY_CODES[`numpad ${i}`] = 96 + i;
}
for (let i = 0; i < 26; i++) KEY_CODES[String.fromCharCode(97 + i)] = 65 + i;
for (let i = 1; i <= 12; i++) KEY_CODES[`f${i}`] = 111 + i;

const PAD_LABELS = [
  "BUTTON_1",
  "BUTTON_2",
  "BUTTON_3",
  "BUTTON_4",
  "LEFT_TOP_SHOULDER",
  "RIGHT_TOP_SHOULDER",
  "LEFT_BOTTOM_SHOULDER",
  "RIGHT_BOTTOM_SHOULDER",
  "SELECT",
  "START",
  "LEFT_STICK",
  "RIGHT_STICK",
  "DPAD_UP",
  "DPAD_DOWN",
  "DPAD_LEFT",
  "DPAD_RIGHT",
];
const PAD_AXES = [
  "LEFT_STICK_X",
  "LEFT_STICK_Y",
  "RIGHT_STICK_X",
  "RIGHT_STICK_Y",
];

/** The first of the eight stick halves: left X+, X-, Y+, Y-, then the right stick. */
const FIRST_AXIS = 16;
const LAST_AXIS = 23;
const AXIS_THRESHOLD = 0.5;
const STICK_DEADZONE = 0.12;
const FULL_TILT = 127;

/** What one player holds on the touch controls. */
export interface TouchState {
  buttons: number;
  /** Left stick, from -1 to 1. */
  x: number;
  y: number;
  /** Right stick, which consoles without one use for extra buttons. */
  rx: number;
  ry: number;
}

export const NO_TOUCH: TouchState = { buttons: 0, x: 0, y: 0, rx: 0, ry: 0 };

/**
 * The player's own mapping for a game: what they set inside EmulatorJS, or else
 * what the instance configures for the core, or else EmulatorJS's defaults.
 */
export function controlsFor(
  romId: number,
  configured: Record<number, Record<number, EjsControlsButton>> | null,
): ControlMap {
  return remapped(romId) ?? configured?.[0] ?? DEFAULT_CONTROLS;
}

/** The mapping EmulatorJS stored for this game, under a key RomM only knows in part. */
function remapped(romId: number): ControlMap | null {
  try {
    // EmulatorJS keeps its settings per browser, without RomM's user scope.
    /* eslint-disable romm/no-unscoped-local-storage */
    const key = Object.keys(localStorage).find(
      (name) => name.startsWith(`ejs-${romId}-`) && name.endsWith("-settings"),
    );
    const stored: unknown = key && JSON.parse(localStorage.getItem(key) ?? "");
    /* eslint-enable romm/no-unscoped-local-storage */
    const controls = (
      stored as { controlSettings?: Record<number, ControlMap> } | undefined
    )?.controlSettings?.[0];
    return controls && Object.keys(controls).length ? controls : null;
  } catch {
    return null;
  }
}

function keyCode(value: string | number | undefined): number {
  if (typeof value === "number") return value;
  return KEY_CODES[value?.toString().toLowerCase() ?? ""] ?? 0;
}

/** Reads this player's keyboard, gamepad and touch controls as one pad. */
export class ControlReader {
  readonly touch: TouchState = { ...NO_TOUCH };
  private readonly keys = new Map<number, number[]>();
  private readonly pad: { control: number; label: string }[] = [];
  private readonly held = new Set<number>();
  private readonly analog: boolean;
  private readonly getPads: () => readonly (Gamepad | null)[];

  /**
   * Args:
   *   analog: whether the console has a stick. Without one, the gamepad's stick acts as the d-pad.
   */
  constructor(
    controls: ControlMap,
    analog: boolean,
    getPads: () => readonly (Gamepad | null)[] = () =>
      navigator.getGamepads?.() ?? [],
  ) {
    this.analog = analog;
    this.getPads = getPads;
    for (let control = 0; control <= LAST_AXIS; control++) {
      const { value, value2 } = controls[control] ?? {};
      const code = keyCode(value);
      if (code) {
        this.keys.set(code, [...(this.keys.get(code) ?? []), control]);
      }
      if (value2 !== undefined && value2 !== "") {
        this.pad.push({ control, label: String(value2) });
      }
    }
  }

  uses(code: number): boolean {
    return this.keys.has(code);
  }

  /** Whether the game uses this key, so the page should not. */
  press(code: number): boolean {
    if (!this.uses(code)) return false;
    this.held.add(code);
    return true;
  }

  release(code: number): void {
    this.held.delete(code);
  }

  reset(): void {
    this.held.clear();
    Object.assign(this.touch, NO_TOUCH);
  }

  read(): PadInput {
    const tilt = Array.from({ length: LAST_AXIS + 1 }, () => 0);
    for (const code of this.held) {
      for (const control of this.keys.get(code)!) tilt[control] = 1;
    }
    for (const pad of this.getPads()) {
      if (!pad?.connected) continue;
      for (const { control, label } of this.pad) {
        tilt[control] = Math.max(tilt[control]!, padValue(pad, label, control));
      }
      if (!this.analog) this.steer(pad, tilt);
    }
    const { touch } = this;
    for (const [i, value] of [touch.x, touch.y, touch.rx, touch.ry].entries()) {
      const at = FIRST_AXIS + i * 2;
      tilt[at] = Math.max(tilt[at]!, value);
      tilt[at + 1] = Math.max(tilt[at + 1]!, -value);
    }
    let { buttons } = touch;
    for (let bit = 0; bit < FIRST_AXIS; bit++) {
      if (tilt[bit]! > AXIS_THRESHOLD) buttons |= 1 << bit;
    }
    let sticks = 0;
    for (let axis = 0; axis < 4; axis++) {
      const at = FIRST_AXIS + axis * 2;
      const value = Math.round((tilt[at]! - tilt[at + 1]!) * FULL_TILT);
      sticks |= (value & 0xff) << (axis * 8);
    }
    return { buttons, sticks: sticks >>> 0 };
  }

  /** Turns the left stick into the d-pad. */
  private steer(pad: Gamepad, tilt: number[]): void {
    const [x = 0, y = 0] = pad.axes;
    if (y < -AXIS_THRESHOLD) tilt[PAD.up] = 1;
    if (y > AXIS_THRESHOLD) tilt[PAD.down] = 1;
    if (x < -AXIS_THRESHOLD) tilt[PAD.left] = 1;
    if (x > AXIS_THRESHOLD) tilt[PAD.right] = 1;
  }
}

/** How far a mapped pad control is pressed, from 0 to 1. */
function padValue(pad: Gamepad, label: string, control: number): number {
  const [name, sign] = label.split(":");
  const axis = PAD_AXES.indexOf(name!);
  if (axis >= 0 && sign) {
    const value = (pad.axes[axis] ?? 0) * Number(sign);
    if (control < FIRST_AXIS) return value > AXIS_THRESHOLD ? 1 : 0;
    return value > STICK_DEADZONE ? Math.min(1, value) : 0;
  }
  const named = PAD_LABELS.indexOf(label);
  const button = pad.buttons[named >= 0 ? named : Number(label)];
  return button?.pressed ? 1 : 0;
}
