#!/usr/bin/env node
// synctest.mjs for cores that draw with WebGL: runs in headless Chromium, with
// one straight and one rewound copy of the game, each on its own canvas.
// Usage: synctest-gl.mjs <core> <game> [frames] [depth] [frame.png]
import { createReadStream, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { basename, resolve } from "node:path";

const [core, game, frames = "1800", depth = "8", picture] =
  process.argv.slice(2);
const { chromium } = createRequire(import.meta.url)("playwright");

const dist = resolve(import.meta.dirname, "dist");
const server = createServer((request, response) => {
  const name = basename(request.url);
  const type = { mjs: "text/javascript", wasm: "application/wasm" };
  const file = name === "game" ? resolve(game) : resolve(dist, name);
  response.setHeader(
    "Content-Type",
    type[name.split(".").pop()] ?? "text/html",
  );
  // Isolation gives performance.now() its 5 microsecond steps.
  response.setHeader("Cross-Origin-Opener-Policy", "same-origin");
  response.setHeader("Cross-Origin-Embedder-Policy", "require-corp");
  if (name === "" || name === "page") return response.end("<!doctype html>");
  createReadStream(file)
    .on("error", () => response.writeHead(404).end())
    .pipe(response);
});
await new Promise((done) => server.listen(0, "127.0.0.1", done));
const origin = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch({
  args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage();
page.on("console", (message) => {
  if (process.env.VERBOSE || message.type() === "log")
    console.log(message.text());
});
page.on("pageerror", (error) => console.log(`page error: ${error.stack}`));
await page.goto(`${origin}/page`);

const result = await page.evaluate(
  async ({ core, total, back }) => {
    const bytes = new Uint8Array(await (await fetch("/game")).arrayBuffer());
    const factory = (await import(`/${core}.mjs`)).default;
    const load = async () => {
      const canvas = document.createElement("canvas");
      canvas.width = 640;
      canvas.height = 480;
      document.body.append(canvas);
      const nc = await factory({ canvas });
      const ptr = nc._malloc(bytes.length);
      nc.HEAPU8.set(bytes, ptr);
      if (!nc._nc_load_game(ptr, bytes.length, nc.stringToNewUTF8("/game.z64")))
        throw new Error("The core refused the game");
      nc.gl = canvas.getContext("webgl2");
      nc.canvas = canvas;
      return nc;
    };

    let seed = 12345;
    const random = () =>
      (seed = (Math.imul(seed, 1103515245) + 12345) >>> 0) >>> 16;
    const stick = () => (random() % 161) - 80;
    const inputs = [];
    for (let f = 0; f < total; f++) {
      const before = inputs[f - 1] ?? [
        [0, 0, 0],
        [0, 0, 0],
      ];
      inputs.push([
        f % 7 ? before[0] : [random() & 1, stick() * 400, stick() * 400],
        f % 11 ? before[1] : [random() & 1, stick() * 400, stick() * 400],
      ]);
    }
    const press = (nc, port, [buttons, x, y]) =>
      nc._nc_set_input(port, buttons, (x & 0xffff) | (y << 16), 0);
    const times = { shown: [], drawn: [], muted: [], save: [], load: [] };
    const rollback = Array.from({ length: back + 1 }, () => []);
    const timed = (list, work) => {
      const start = performance.now();
      const result = work();
      list.push(performance.now() - start);
      return result;
    };

    const straight = await load();
    const rolled = await load();
    const differences = [];
    let failures = 0;
    for (let f = 0; f < total; f++) {
      for (const port of [0, 1]) press(straight, port, inputs[f][port]);
      const start = performance.now();
      straight._nc_run(1);
      times.shown.push(performance.now() - start);
      straight.gl.finish();
      times.drawn.push(performance.now() - start);
      timed(times.save, () => straight._nc_save(0));

      // Guess wrong for 1 to `back` frames, rewind, replay as a session would.
      const span = 1 + (f % back);
      if (f % (back + 3) === 0 && f + span <= total) {
        rolled._nc_save(1);
        for (let i = 0; i < span; i++) {
          press(rolled, 0, inputs[f + i][0]);
          press(rolled, 1, [1, -30000, 30000]);
          rolled._nc_run(i % 2);
          rolled._nc_save(2 + i);
        }
        const from = performance.now();
        timed(times.load, () => rolled._nc_load(1));
        for (let i = 0; i < span; i++) {
          for (const port of [0, 1]) press(rolled, port, inputs[f + i][port]);
          timed(times.muted, () => rolled._nc_run(0));
          rolled._nc_save(2 + i);
        }
        rollback[span].push(performance.now() - from);
        rolled._nc_load(1);
      }
      for (const port of [0, 1]) press(rolled, port, inputs[f][port]);
      timed(times.muted, () => rolled._nc_run(f % 5 === 0 ? 1 : 0));
      if (f % 5 === 0) times.muted.pop();
      rolled._nc_save(0);
      if (straight._nc_hash(0) !== rolled._nc_hash(0) && failures++ < 3) {
        const size = straight._nc_state_size();
        const copy = (nc) => {
          const at = nc._nc_slot(0);
          return nc.HEAPU8.slice(at, at + size);
        };
        const [a, b] = [copy(straight), copy(rolled)];
        const at = [];
        for (let i = 0; i < size && at.length < 12; i++)
          if (a[i] !== b[i]) at.push(i.toString(16));
        differences.push(`frame ${f}: states differ at ${at.join(", ")}`);
      }
    }
    const spread = (list) => {
      const sorted = [...list].sort((a, b) => a - b);
      const at = (p) =>
        +(sorted[Math.floor((sorted.length - 1) * p)] ?? 0).toFixed(3);
      return { median: at(0.5), p95: at(0.95), max: at(1) };
    };
    const counters = {};
    for (const nc of [straight, rolled])
      for (const name of Object.keys(nc))
        if (name.startsWith("_nc_count_"))
          (counters[name.slice(10)] ??= []).push(nc[name]());
    return {
      differences,
      counters,
      failures,
      finalHash: rolled._nc_hash(0) >>> 0,
      stateBytes: straight._nc_state_size(),
      fps: straight._nc_fps(),
      size: [straight._nc_video_width(), straight._nc_video_height()],
      ms: Object.fromEntries(
        Object.entries(times).map(([key, list]) => [key, spread(list)]),
      ),
      rollbackMs: rollback.slice(1).map(spread),
    };
  },
  { core, total: Number(frames), back: Number(depth) },
);
if (picture)
  writeFileSync(picture, await page.locator("canvas").first().screenshot());
await browser.close();
server.close();
console.log(JSON.stringify({ core, frames: Number(frames), ...result }));
process.exitCode = result.failures ? 1 : 0;
