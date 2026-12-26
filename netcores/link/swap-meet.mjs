// Loads gambatte_link and plays the homebrew trading game on it.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const DIST = resolve(import.meta.dirname, "../dist");
const PAD = { b: 0, select: 2, start: 3, up: 4, down: 5, left: 6, right: 7 };
const bit = (key) => 1 << (PAD[key] ?? 8);

/** One core with a game in each machine. */
export async function linked(games, { view = 0, clock = 1_800_000_000 } = {}) {
  const url = pathToFileURL(resolve(DIST, "gambatte_link.mjs"));
  const nc = await (await import(url.href)).default();
  const copy = (name) => {
    const bytes = readFileSync(resolve(DIST, name));
    const ptr = nc._malloc(bytes.length);
    nc.HEAPU8.set(bytes, ptr);
    return [ptr, bytes.length];
  };
  nc._nc_link_set_clock(clock);
  if (!nc._nc_link_insert(1, ...copy(games[1])))
    throw new Error(`The core refused ${games[1]}`);
  if (!nc._nc_load_game(...copy(games[0]), nc.stringToNewUTF8("/game")))
    throw new Error(`The core refused ${games[0]}`);
  nc._nc_link_view(view);
  return nc;
}

export function sram(nc, machine) {
  const at = nc._nc_link_sram(machine);
  return nc.HEAPU8.slice(at, at + nc._nc_link_sram_size(machine));
}

export function rtc(nc, machine) {
  const at = nc._nc_link_rtc(machine);
  return nc.HEAPU8.slice(at, at + nc._nc_link_rtc_size(machine));
}

/** Whether the state in `slot` was taken while a byte was on the cable. */
export function midByte(nc, slot) {
  const TRANSFER_OPEN = 80;
  return nc.HEAPU8[nc._nc_slot(slot) + TRANSFER_OPEN] === 1;
}

const HEADER = 4;
const ITEM = 64;
const SLOTS = 6;
const KINDS = ["-", "apple", "pear", "plum", "ruby", "opal", "jade"];

/** What the game saved: the bag, whether its sum holds, and the raw items. */
export function bag(nc, machine) {
  const bytes = sram(nc, machine);
  const end = HEADER + ITEM * SLOTS;
  let low = 0;
  let high = 0;
  for (const byte of bytes.subarray(0, end)) {
    low = (low + byte) & 0xff;
    high = (high + low) & 0xff;
  }
  const raw = Array.from({ length: bytes[2] }, (_, i) =>
    Buffer.from(
      bytes.subarray(HEADER + i * ITEM, HEADER + (i + 1) * ITEM),
    ).toString("hex"),
  );
  return {
    intact: bytes[0] === 0xb0 && bytes[end] === low && bytes[end + 1] === high,
    trades: bytes[3],
    items: raw.map((hex) => KINDS[parseInt(hex.slice(0, 2), 16)]),
    raw,
  };
}

export const LINK_START = 230;
export const LINK_END = 900;
export const FRAMES = 1000;

// Player 0 trades the pear for player 1's jade. Presses are [frame, key, held].
const ROUTE = [
  [140, "up", 35],
  [176, "right", 25],
];
const SCRIPT = [
  [
    [60, "a", 4],
    ...ROUTE,
    [230, "a", 4],
    [500, "down", 4],
    [520, "a", 4],
    [640, "a", 4],
    [900, "a", 4],
  ],
  [
    [50, "down", 4],
    [70, "a", 4],
    ...ROUTE,
    [237, "a", 4],
    [480, "down", 4],
    [495, "down", 4],
    [560, "a", 4],
    [655, "a", 4],
    [910, "a", 4],
  ],
];

/** Both players' buttons, by player and then by frame. */
export const BUTTONS = SCRIPT.map((presses, player) => {
  // The game reads Start and ignores it: a guess can go wrong on any frame
  // without changing the trade.
  const frames = Uint16Array.from({ length: FRAMES }, (_, f) =>
    Math.imul((f >> 2) + player * 31, 2654435761) >>> 30 === 0
      ? bit("start")
      : 0,
  );
  for (const [at, key, held] of presses)
    for (let f = at; f < at + held; f++) frames[f] |= bit(key);
  return frames;
});

export const PAIRS = [
  ["swap-meet.gb", "swap-meet.gb"],
  ["swap-meet-double.gbc", "swap-meet-double.gbc"],
  ["swap-meet-fast.gbc", "swap-meet-fast.gbc"],
  ["swap-meet.gb", "swap-meet-double.gbc"],
  ["swap-meet-double.gbc", "swap-meet.gb"],
  ["swap-meet.gb", "swap-meet-fast.gbc"],
  ["swap-meet-fast.gbc", "swap-meet.gb"],
];
