#!/usr/bin/env node
// Checks that a core lands on the same bytes and the same picture as a machine
// that ran straight through, and times the operations rollback is made of:
//  - "rolled" rewinds and replays every few frames on wrong guesses;
//  - "joined" plays something else, then loads the first machine's state.
// Both start with a dirty heap and stack, so uninitialised memory shows up.
// Usage: synctest.mjs <core> <game> [frames] [depth] [frame.ppm]
import { writeFileSync } from "node:fs";
import { bootCore, dirtyStack, randomInputs } from "./harness.mjs";

const [core, game, frames = "1800", depth = "8", picture] =
  process.argv.slice(2);
const total = Number(frames);
const back = Number(depth);
const inputs = randomInputs(total);

const time = { run: 0, show: 0, save: 0, load: 0 };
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

const states = (nc) =>
  nc.HEAPU8.subarray(nc._nc_slot(0), nc._nc_slot(0) + nc._nc_state_size());
const screen = (nc) =>
  nc.HEAPU8.subarray(
    nc._nc_video(),
    nc._nc_video() + nc._nc_video_width() * nc._nc_video_height() * 4,
  );
const sound = (nc) =>
  nc.HEAP16.subarray(
    nc._nc_audio() >> 1,
    (nc._nc_audio() >> 1) + nc._nc_audio_frames() * 2,
  );
// How many rewinds undid a frame that had really gone another way.
let wrongGuesses = 0;
let guess = 0;
// Sound is reported and not judged: resamplers in front of the speakers keep a
// little history that no state holds and no game can read.
const audio = { peak: 0, differs: 0, by: 0 };
const failures = { rolled: 0, joined: 0, picture: 0 };
const compare = (nc, name, f) => {
  dirtyStack(nc);
  nc._nc_save(0);
  if (Buffer.compare(screen(straight), screen(nc)) && failures.picture++ < 3)
    console.log(`frame ${f}: ${name} shows another picture`);
  const [heard, expected] = [sound(nc), sound(straight)];
  const by = heard.reduce(
    (most, v, i) => Math.max(most, Math.abs(v - (expected[i] ?? 0))),
    0,
  );
  audio.by = Math.max(audio.by, by);
  if (by || heard.length !== expected.length) audio.differs++;
  if (straight._nc_hash(0) === nc._nc_hash(0) || failures[name]++ >= 3) return;
  const [a, b] = [states(straight), states(nc)];
  const at = [];
  for (let i = 0; i < a.length && at.length < 8; i++)
    if (a[i] !== b[i]) at.push(i);
  console.log(`frame ${f}: ${name} differs at bytes ${at.join(", ")}`);
};

const straight = await bootCore(core, game);
const rolled = await bootCore(core, game, true);
const joined = await bootCore(core, game, true);
const join = total >> 1;
for (let f = 0; f < total; f++) {
  step(straight, f, 1);
  straight._nc_save(0);
  for (const v of sound(straight))
    audio.peak = Math.max(audio.peak, Math.abs(v));

  // Guess both pads wrong for `back` frames, then rewind and replay them right.
  if (f % back === 0 && f + back <= total) {
    timed("save", () => rolled._nc_save(1));
    for (let i = 0; i < back; i++) {
      rolled._nc_set_input(0, ~inputs[f + i][0] & 0xfff3, 0, 0);
      rolled._nc_set_input(1, ~inputs[f + i][1] & 0xfff3, 0, 0);
      timed("run", () => rolled._nc_run(0));
    }
    rolled._nc_save(2);
    guess = rolled._nc_hash(2);
    timed("load", () => rolled._nc_load(1));
  }
  dirtyStack(rolled);
  timed("show", () => step(rolled, f, 1));
  compare(rolled, "rolled", f);
  if (f % back === back - 1 && guess !== rolled._nc_hash(0)) wrongGuesses++;

  if (f < join) step(joined, total - 1 - f, 1);
  else if (f === join) {
    states(joined).set(states(straight));
    joined._nc_load(0);
  } else {
    step(joined, f, 1);
    // Saved less often than the others, so a save that changes the game shows.
    if (f % 5 === 0) compare(joined, "joined", f);
  }
}
if (picture) {
  const [w, h] = [straight._nc_video_width(), straight._nc_video_height()];
  const px = screen(straight);
  const rgb = Buffer.alloc(w * h * 3);
  for (let i = 0; i < w * h; i++) rgb.set(px.subarray(i * 4, i * 4 + 3), i * 3);
  writeFileSync(
    picture,
    Buffer.concat([Buffer.from(`P6 ${w} ${h} 255\n`), rgb]),
  );
}
const failed = Object.values(failures).some(Boolean);
const rewinds = Math.floor(total / back);
console.log(
  JSON.stringify({
    core,
    frames: total,
    depth: back,
    failures,
    wrongGuesses: `${wrongGuesses}/${rewinds}`,
    audio,
    stateBytes: straight._nc_state_size(),
    lastHash: straight._nc_hash(0).toString(16),
    fps: straight._nc_fps(),
    runMs: +(time.run / (rewinds * back)).toFixed(3),
    showMs: +(time.show / total).toFixed(3),
    saveMs: +(time.save / rewinds).toFixed(3),
    loadMs: +(time.load / rewinds).toFixed(3),
  }),
);
process.exitCode = failed ? 1 : 0;
