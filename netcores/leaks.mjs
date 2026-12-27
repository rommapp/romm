#!/usr/bin/env node
// Lists what a core's state leaves out: runs ahead on other inputs, loads the
// state from before, and names every variable that did not come back. Not all of
// them matter (caches, sound history), but each one needs a reason.
// Usage: leaks.mjs <core> <game> <map> [frames] [depth] (build.py writes the map
// into its work folder)
import { readFileSync } from "node:fs";
import { bootCore, randomInputs } from "./harness.mjs";

const [core, game, map, frames = "600", depth = "8"] = process.argv.slice(2);
const total = Number(frames);
const back = Number(depth);

const symbols = [];
let end = 0;
for (const line of readFileSync(map, "utf8").split("\n")) {
  const row = /^\s*([0-9a-f]+)\s+[0-9a-f]+\s+([0-9a-f]+)\s+(.*)$/.exec(line);
  const name = /\(\.(?:t?bss|data)\.?(.*)\)$/.exec(row?.[3] ?? "");
  if (!name) continue;
  const file = /([^/(]+)\.o\)?:/.exec(row[3])?.[1] ?? "?";
  const start = parseInt(row[1], 16);
  const size = parseInt(row[2], 16);
  symbols.push({ start, size, name: `${file}: ${name[1]}` });
  end = Math.max(end, start + size);
}
symbols.sort((a, b) => a.start - b.start);
const symbolAt = (at) => {
  let [low, high] = [0, symbols.length];
  while (low < high) {
    const mid = (low + high) >> 1;
    if (symbols[mid].start <= at) low = mid + 1;
    else high = mid;
  }
  const symbol = symbols[low - 1];
  return symbol && at < symbol.start + symbol.size ? symbol : null;
};

const straight = await bootCore(core, game);
const rolled = await bootCore(core, game);
const inputs = randomInputs(total + back);
const run = (nc, pads) => {
  pads.forEach((pad, port) => nc._nc_set_input(port, pad, 0, 0));
  nc._nc_run(1);
};
// The slots differ by design, so they are made before anything is compared.
for (const nc of [straight, rolled]) [0, 1].forEach((s) => nc._nc_slot(s));

// A heap block is named after the global pointer that comes closest before it.
let pointers;
const pointerBelow = (at) => {
  pointers ??= symbols
    .filter(({ name }) => !name.startsWith("dlmalloc"))
    .flatMap(({ start, size, name }) => {
      const words = [];
      for (let i = (start + 3) & ~3; i + 4 <= start + size; i += 4) {
        const to = new DataView(straight.HEAPU8.buffer).getUint32(i, true);
        if (to > end + (1 << 20) && to < straight.HEAPU8.length)
          words.push({ to, name: `${name} +${(i - start).toString(16)}` });
      }
      return words;
    })
    .sort((a, b) => a.to - b.to);
  return pointers.findLast(({ to }) => to <= at) ?? { to: 0, name: "?" };
};
const found = new Map();
const note = (at, frame) => {
  const symbol = symbolAt(at);
  // Between the globals and the heap lies the stack.
  if (!symbol && at < end + (1 << 20)) return;
  const pointer = symbol ? null : pointerBelow(at);
  const base = symbol?.start ?? pointer.to;
  const name = symbol?.name ?? `*(${pointer.name})`;
  const leak = found.get(name) ?? { offsets: new Set(), frames: new Set() };
  leak.frames.add(frame);
  if (leak.offsets.size < 12) leak.offsets.add((at - base).toString(16));
  found.set(name, leak);
};
for (let f = 0; f < total; f++) {
  run(straight, inputs[f]);
  if (f % back) continue;
  straight._nc_save(1);
  while (rolled.HEAPU8.length < straight.HEAPU8.length) rolled._malloc(1 << 20);
  rolled.HEAPU8.set(straight.HEAPU8);
  for (let i = 1; i <= back; i++)
    run(
      rolled,
      inputs[f + i].map((pad) => ~pad & 0xfff3),
    );
  rolled._nc_load(1);
  const a = straight.HEAPU8;
  const b = rolled.HEAPU8;
  const words = [a, b].map((bytes) => new Uint32Array(bytes.buffer));
  for (let w = 0; w < words[0].length; w++) {
    if (words[0][w] === words[1][w]) continue;
    for (let i = w * 4; i < w * 4 + 4; i++) if (a[i] !== b[i]) note(i, f);
  }
}
for (const [name, { offsets, frames: at }] of [...found].sort())
  console.log(`${name}  +${[...offsets].join(" +")}  (${at.size} rewinds)`);
