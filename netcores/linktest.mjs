#!/usr/bin/env node
// Proves the link cable: trades with rewinds on every frame, trades between
// two rollback sessions over a bad line, misused serial ports, and timing.
// Usage: linktest.mjs [rewind|online|again|probe|time ...]
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import {
  BUTTONS,
  FRAMES,
  LINK_END,
  LINK_START,
  PAIRS,
  bag,
  linked,
  midByte,
  rtc,
  sram,
} from "./link/swap-meet.mjs";

// The session is TypeScript written for a bundler: its imports have no suffix.
registerHooks({
  resolve: (name, context, next) =>
    next(/^\.\/\w+$/.test(name) ? `${name}.ts` : name, context),
});
const { RollbackSession } =
  await import("../frontend/src/islands/netplay/rollback/session.ts");

const A = 1 << 8;
const B = 1 << 0;
const START = 1 << 3;
const report = (test, result) =>
  console.log(JSON.stringify({ test, ...result }));

function step(nc, buttons, show = 0) {
  nc._nc_set_input(0, buttons[0], 0, 0);
  nc._nc_set_input(1, buttons[1], 0, 0);
  nc._nc_run(show);
}
const at = (frame) => BUTTONS.map((buttons) => buttons[frame] ?? 0);

/** Runs the scripted trade without a single rewind. */
async function straightRun(pair, options) {
  const nc = await linked(pair, options);
  const hashes = [];
  for (let f = 0; f < FRAMES; f++) {
    nc._nc_save(0);
    hashes.push(nc._nc_hash(0));
    step(nc, at(f), 1);
  }
  return { nc, hashes };
}

function assertTraded(nc) {
  const [first, second] = [bag(nc, 0), bag(nc, 1)];
  assert.deepEqual(first.items, ["apple", "jade", "plum"]);
  assert.deepEqual(second.items, ["ruby", "opal", "pear"]);
  assert.ok(first.intact && second.intact);
  assert.deepEqual([first.trades, second.trades], [1, 1]);
}

/** Rewinds on every frame after `depth` frames of wrong guesses. */
async function rewind() {
  for (const [index, pair] of PAIRS.entries()) {
    // The odd pairs repeat the even ones with the machines swapped.
    const depths =
      index < 3 ? [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] : [1, 5, 12];
    const straight = await straightRun(pair);
    assertTraded(straight.nc);
    for (const depth of depths) {
      // The other machine is on show here, which must change nothing.
      const rolled = await linked(pair, { view: 1 });
      let failures = 0;
      let midway = 0;
      for (let f = 0; f < FRAMES; f++) {
        rolled._nc_save(1);
        for (let i = 0; i < depth; i++) {
          const [own, other] = at(f + i);
          step(rolled, [own, ~other & 0xff3]);
        }
        rolled._nc_load(1);
        rolled._nc_save(0);
        if (rolled._nc_hash(0) !== straight.hashes[f]) failures++;
        if (midByte(rolled, 1)) midway++;
        step(rolled, at(f), 1);
      }
      assertTraded(rolled);
      assert.deepEqual(sram(rolled, 0), sram(straight.nc, 0));
      assert.deepEqual(sram(rolled, 1), sram(straight.nc, 1));
      report("rewind", { pair, depth, failures, midway });
      assert.equal(failures, 0);
      assert.ok(midway > 0, "No rewind landed inside a byte");
    }
  }
}

const adapt = (nc) => ({
  setInput: (player, { buttons }) => nc._nc_set_input(player, buttons, 0, 0),
  run: (show) => nc._nc_run(show ? 1 : 0),
  save: (slot) => nc._nc_save(slot),
  load: (slot) => nc._nc_load(slot),
  hash: (slot) => nc._nc_hash(slot),
});

/** Two peers, each on its own core, over a line measured in frames. */
async function online() {
  const lines = [
    { name: "150 ms round trip, 5% loss", delay: 4.5, jitter: 2, loss: 0.05 },
    { name: "150 ms each way, 10% loss", delay: 9, jitter: 2, loss: 0.1 },
  ];
  for (const line of lines)
    for (const pair of PAIRS) {
      let seed = 7;
      const random = () =>
        (seed = (Math.imul(seed, 1103515245) + 12345) >>> 0) / 2 ** 32;
      let now = 0;
      let wire = [];
      let desyncs = 0;
      const cores = await Promise.all(
        [0, 1].map((view) => linked(pair, { view })),
      );
      const sessions = cores.map(
        (nc, localPlayer) =>
          new RollbackSession({
            core: adapt(nc),
            players: 2,
            localPlayer,
            onDesync: () => desyncs++,
            send: (bytes) => {
              if (random() < line.loss) return;
              const due = now + line.delay + random() * line.jitter;
              wire.push({ due, to: 1 - localPlayer, bytes });
            },
          }),
      );
      // Past the end both play on neutral, so the last guesses settle too.
      const end = FRAMES + 60;
      while (sessions.some(({ stats }) => stats.frame < end)) {
        assert.ok(++now < end * 20, "The sessions are stuck");
        const due = wire.filter((packet) => packet.due <= now);
        wire = wire.filter((packet) => packet.due > now);
        for (const { to, bytes } of due) sessions[to].receive(bytes);
        for (const [player, session] of sessions.entries())
          session.advance({
            buttons: BUTTONS[player][session.stats.frame] ?? 0,
            sticks: 0,
          });
      }
      const { nc } = await straightRun(pair);
      for (const core of cores) {
        assertTraded(core);
        for (const machine of [0, 1])
          assert.deepEqual(sram(core, machine), sram(nc, machine));
      }
      const { stats } = sessions[0];
      report("online", {
        line: line.name,
        pair,
        desyncs,
        checked: stats.checked,
        rollbacks: stats.rollbacks,
        deepest: stats.deepest,
        stalls: stats.stalls,
        ticks: now,
      });
      assert.equal(desyncs, 0);
      assert.ok(stats.rollbacks > 10 && stats.checked > 10);
    }
}

/** Saves and clocks put back before power-on, then a second trade. */
async function again() {
  const pair = PAIRS[3];
  const { nc: first } = await straightRun(pair);
  const second = await linked(pair, { clock: 1_800_100_000 });
  for (const machine of [0, 1]) {
    second.HEAPU8.set(sram(first, machine), second._nc_link_sram(machine));
    second.HEAPU8.set(rtc(first, machine), second._nc_link_rtc(machine));
  }
  for (let f = 0; f < FRAMES; f++) step(second, at(f));
  const bags = [bag(second, 0), bag(second, 1)];
  report("again", { items: bags.map(({ items }) => items) });
  assert.deepEqual(
    bags.map(({ trades, intact }) => [trades, intact]),
    [
      [2, true],
      [2, true],
    ],
  );
  // The second trade swaps the same two places back.
  assert.deepEqual(bags[0].items, ["apple", "pear", "plum"]);
  assert.deepEqual(bags[1].items, ["ruby", "opal", "jade"]);

  // A clock saved in the future must not hang the core.
  const future = await linked(pair, { clock: 1000 });
  future.HEAPU8.set(rtc(first, 0), future._nc_link_rtc(0));
  for (let f = 0; f < 300; f++) step(future, at(f));
}

/** Serial ports used in ways no trade does. */
async function probe() {
  const play = async (first, second) => {
    const nc = await linked(["cable-probe.gb", "cable-probe.gb"]);
    for (let f = 0; f < 90; f++)
      step(
        nc,
        [first, second].map((presses) => presses[f] ?? 0),
      );
    return [0, 1].map((machine) => {
      const save = sram(nc, machine);
      return { irqs: save[0], bytes: [...save.subarray(2, 2 + save[1])] };
    });
  };
  const open = { irqs: 16, bytes: Array(16).fill(0xff) };
  const idle = { irqs: 0, bytes: [] };
  const cases = {
    "nobody listens": [await play({ 30: A }, {}), [open, idle]],
    "both clock at once": [await play({ 30: A }, { 30: A }), [open, open]],
    "one listens": [
      await play({ 30: B }, { 40: A }),
      [
        { irqs: 1, bytes: [0xc0] },
        { irqs: 16, bytes: [0x5a, ...Array(15).fill(0xff)] },
      ],
    ],
    "gives up its own clock, then listens": [
      await play({ 30: START }, { 40: A }),
      [
        { irqs: 1, bytes: [0xc0] },
        { irqs: 16, bytes: [0x5a, ...Array(15).fill(0xff)] },
      ],
    ],
  };
  for (const [name, [got, wanted]] of Object.entries(cases)) {
    assert.deepEqual(got, wanted, name);
    report("probe", { name });
  }
}

/** Times what a rollback is made of, over the linked part of the game. */
async function time() {
  // The trading game sleeps between frames; the probe never does.
  const busy = ["cable-probe.gb", "cable-probe.gb"];
  for (const pair of [...PAIRS.slice(0, 3), busy]) {
    const nc = await linked(pair);
    const spent = { run: [], save: [], load: [], hash: [] };
    const timed = (key, work) => {
      const start = performance.now();
      work();
      spent[key].push(performance.now() - start);
    };
    for (let f = 0; f < FRAMES; f++) {
      timed("save", () => nc._nc_save(1));
      timed("run", () => step(nc, at(f)));
      timed("load", () => nc._nc_load(1));
      timed("hash", () => nc._nc_hash(1));
      step(nc, at(f), 1);
    }
    const result = { pair, stateBytes: nc._nc_state_size() };
    for (const [key, all] of Object.entries(spent)) {
      const linkedOnly = all.slice(LINK_START, LINK_END).sort((a, b) => a - b);
      const pick = (part) =>
        +linkedOnly[Math.floor(linkedOnly.length * part)].toFixed(3);
      result[`${key}Ms`] = { median: pick(0.5), p95: pick(0.95) };
    }
    report("time", result);
  }
}

const tests = { rewind, online, again, probe, time };
const chosen = process.argv.slice(2);
for (const name of chosen.length ? chosen : Object.keys(tests))
  await tests[name]();
