import type { TouchState } from "./controls";

/** A libretro joypad bit, as the cores read it. */
export const PAD = {
  b: 0,
  y: 1,
  select: 2,
  start: 3,
  up: 4,
  down: 5,
  left: 6,
  right: 7,
  a: 8,
  x: 9,
  l: 10,
  r: 11,
  l2: 12,
  r2: 13,
} as const;

export interface PadButton {
  /** What the console prints on the button. */
  label: string;
  /** The joypad bit it presses, or the way it pushes the right stick. */
  bit?: number;
  stick?: Pick<TouchState, "rx" | "ry">;
}

/** The on-screen controls of a console. */
export interface PadLayout {
  /** Whether it has an analog stick. */
  analog: boolean;
  /** Rows of face buttons, top first. */
  face: PadButton[][];
  shoulders: PadButton[];
  system: PadButton[];
}

const button = (label: string, bit: number): PadButton => ({ label, bit });
const push = (label: string, rx: number, ry: number): PadButton => ({
  label,
  stick: { rx, ry },
});

const START = button("START", PAD.start);
const SELECT = button("SELECT", PAD.select);
const SHOULDERS = [button("L", PAD.l), button("R", PAD.r)];

const TWO_BUTTON: PadLayout = {
  analog: false,
  face: [[button("B", PAD.b), button("A", PAD.a)]],
  shoulders: [],
  system: [SELECT, START],
};
const SNES: PadLayout = {
  analog: false,
  face: [
    [button("Y", PAD.y), button("X", PAD.x)],
    [button("B", PAD.b), button("A", PAD.a)],
  ],
  shoulders: SHOULDERS,
  system: [SELECT, START],
};
const GENESIS: PadLayout = {
  analog: false,
  face: [
    [button("X", PAD.l), button("Y", PAD.x), button("Z", PAD.r)],
    [button("A", PAD.y), button("B", PAD.b), button("C", PAD.a)],
  ],
  shoulders: [],
  system: [button("MODE", PAD.select), START],
};
const MASTER_SYSTEM: PadLayout = {
  analog: false,
  face: [[button("1", PAD.b), button("2", PAD.a)]],
  shoulders: [],
  system: [START],
};
const N64: PadLayout = {
  analog: true,
  face: [
    [push("C◀", -1, 0), push("C▲", 0, -1)],
    [push("C▼", 0, 1), push("C▶", 1, 0)],
    [button("B", PAD.y), button("A", PAD.b)],
  ],
  shoulders: [button("L", PAD.l), button("Z", PAD.l2), button("R", PAD.r)],
  system: [START],
};

/** By core, since most cores run one console. */
const BY_CORE: Record<string, PadLayout> = {
  fceumm: TWO_BUTTON,
  nestopia: TWO_BUTTON,
  mednafen_pce: {
    ...TWO_BUTTON,
    face: [[button("II", PAD.b), button("I", PAD.a)]],
  },
  gambatte: TWO_BUTTON,
  gambatte_link: TWO_BUTTON,
  mgba: { ...TWO_BUTTON, shoulders: SHOULDERS },
  snes9x: SNES,
  genesis_plus_gx: GENESIS,
  picodrive: GENESIS,
  smsplus: MASTER_SYSTEM,
  mupen64plus_next: N64,
  parallel_n64: N64,
};

export const DPAD = [
  { way: "up", bit: PAD.up, icon: "mdi-chevron-up", label: "netplay.up" },
  {
    way: "left",
    bit: PAD.left,
    icon: "mdi-chevron-left",
    label: "netplay.left",
  },
  {
    way: "right",
    bit: PAD.right,
    icon: "mdi-chevron-right",
    label: "netplay.right",
  },
  {
    way: "down",
    bit: PAD.down,
    icon: "mdi-chevron-down",
    label: "netplay.down",
  },
] as const;

/** The Master Systems, whose pad has fewer buttons than their core's main console. */
const MASTER_SYSTEMS: ReadonlySet<string> = new Set([
  "sms",
  "sega-mark-iii",
  "sega-game-box-9",
  "sega-master-system-ii",
  "master-system-super-compact",
  "master-system-girl",
]);

export function padLayout(core: string, platformSlug = ""): PadLayout {
  if (MASTER_SYSTEMS.has(platformSlug.toLowerCase())) return MASTER_SYSTEM;
  return BY_CORE[core] ?? SNES;
}
