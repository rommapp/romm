#!/usr/bin/env node
// Rewinds and replays a core, checking that it lands on the same bytes, and
// times the three operations rollback is made of.
// Usage: synctest.mjs <core> <game> [frames] [depth] [frame.ppm]
import { readFileSync, writeFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [core, game, frames = "1800", depth = "8", picture] =
  process.argv.slice(2);
const load = async () => {
  const url = pathToFileURL(
    resolve(import.meta.dirname, "dist", `${core}.mjs`),
  );
  const nc = await (await import(url.href)).default();
  const bytes = readFileSync(game);
  const ptr = nc._malloc(bytes.length);
  nc.HEAPU8.set(bytes, ptr);
  if (
    !nc._nc_load_game(
      ptr,
      bytes.length,
      nc.stringToNewUTF8(`/${basename(game)}`),
    )
  )
    throw new Error("The core refused the game");
  return nc;
};

// Seeded, so a failure can be reproduced.
let seed = 12345;
const random = () =>
  (seed = (Math.imul(seed, 1103515245) + 12345) >>> 0) >>> 16;
const total = Number(frames);
const back = Number(depth);
const inputs = [];
for (let f = 0, a = 0, b = 0; f < total; f++) {
  if (f % 7 === 0) a = random() & 0x0fff;
  if (f % 11 === 0) b = random() & 0x0fff;
  // Start and Select reset some games, so they are pressed rarely.
  inputs.push([a & (f % 97 ? ~0xc : ~0), b & ~0xc]);
}

const time = { run: 0, save: 0, load: 0 };
const timed = (key, work) => {
  const start = performance.now();
  const result = work();
  time[key] += performance.now() - start;
  return result;
};
const step = (nc, f, show = 0) => {
  nc._nc_set_input(0, inputs[f][0], 0, 0);
  nc._nc_set_input(1, inputs[f][1], 0, 0);
  nc._nc_run(show);
};

const straight = await load();
const rolled = await load();
let runs = 0;
let failures = 0;
for (let f = 0; f < total; f++) {
  step(straight, f, 1);
  straight._nc_save(0);

  // Rolled: guess wrong for `back` frames, then rewind and replay them right.
  if (f % back === 0 && f + back <= total) {
    timed("save", () => rolled._nc_save(1));
    for (let i = 0; i < back; i++) {
      rolled._nc_set_input(0, inputs[f + i][0], 0, 0);
      rolled._nc_set_input(1, ~inputs[f + i][1] & 0xff3, 0, 0);
      timed("run", () => rolled._nc_run(0));
      runs++;
    }
    timed("load", () => rolled._nc_load(1));
  }
  timed("run", () => step(rolled, f));
  runs++;
  rolled._nc_save(0);
  if (straight._nc_hash(0) !== rolled._nc_hash(0) && failures++ < 3) {
    const size = straight._nc_state_size();
    const a = straight.HEAPU8.subarray(
      straight._nc_slot(0),
      straight._nc_slot(0) + size,
    );
    const b = rolled.HEAPU8.subarray(
      rolled._nc_slot(0),
      rolled._nc_slot(0) + size,
    );
    const at = [];
    for (let i = 0; i < size && at.length < 8; i++)
      if (a[i] !== b[i]) at.push(i);
    console.log(`frame ${f}: states differ at bytes ${at.join(", ")}`);
  }
}
if (picture) {
  const [w, h] = [straight._nc_video_width(), straight._nc_video_height()];
  const px = straight.HEAPU8.subarray(
    straight._nc_video(),
    straight._nc_video() + w * h * 4,
  );
  const rgb = Buffer.alloc(w * h * 3);
  for (let i = 0; i < w * h; i++) rgb.set(px.subarray(i * 4, i * 4 + 3), i * 3);
  writeFileSync(
    picture,
    Buffer.concat([Buffer.from(`P6 ${w} ${h} 255\n`), rgb]),
  );
}
const rewinds = Math.floor(total / back);
console.log(
  JSON.stringify({
    core,
    frames: total,
    depth: back,
    failures,
    stateBytes: straight._nc_state_size(),
    fps: straight._nc_fps(),
    runMs: +(time.run / runs).toFixed(3),
    saveMs: +(time.save / rewinds).toFixed(3),
    loadMs: +(time.load / rewinds).toFixed(3),
  }),
);
process.exitCode = failures ? 1 : 0;
