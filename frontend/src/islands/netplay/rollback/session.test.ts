import { describe, expect, it } from "vitest";
import { decodePacket, encodePacket, type PadInput } from "./protocol";
import { RollbackSession, type RollbackCore } from "./session";

/** A machine whose whole past shows in one number, so any missed input does too. */
class FakeCore implements RollbackCore {
  value = 1;
  runs = 0;
  shown = 0;
  private readonly held: PadInput[] = [];
  private readonly slots: number[] = [];

  setInput(player: number, input: PadInput) {
    this.held[player] = input;
  }
  run(show: boolean) {
    this.runs++;
    if (show) this.shown++;
    for (const { buttons, sticks } of this.held) {
      this.value = Math.imul(this.value ^ buttons ^ sticks, 16777619) + 7;
    }
  }
  save(slot: number) {
    this.slots[slot] = this.value;
  }
  load(slot: number) {
    this.value = this.slots[slot]!;
  }
  hash(slot: number) {
    return this.slots[slot]! >>> 0;
  }
}

interface Link {
  delay: number;
  jitter?: number;
  loss?: number;
}

/** Two sessions joined by a simulated line, stepped one frame at a time. */
function pair(
  link: Link,
  options: {
    inputDelay?: number;
    onSettled?: (frame: number, core: FakeCore) => void;
  } = {},
) {
  const { onSettled, ...rest } = options;
  let seed = 7;
  const random = () =>
    (seed = (Math.imul(seed, 1103515245) + 12345) >>> 0) / 2 ** 32;
  let now = 0;
  const wire: { at: number; to: number; bytes: Uint8Array }[] = [];
  const cores = [new FakeCore(), new FakeCore()];
  const desyncs: number[] = [];
  const sessions = cores.map(
    (core, localPlayer) =>
      new RollbackSession({
        core,
        players: 2,
        localPlayer,
        ...rest,
        ...(onSettled ? { onSettled: (frame) => onSettled(frame, core) } : {}),
        onDesync: (frame) => desyncs.push(frame),
        send: (bytes) => {
          if (random() < (link.loss ?? 0)) return;
          const at = now + link.delay + random() * (link.jitter ?? 0);
          wire.push({ at, to: 1 - localPlayer, bytes });
        },
      }),
  );
  const deliver = () => {
    for (let i = wire.length - 1; i >= 0; i--) {
      if (wire[i]!.at > now) continue;
      const [packet] = wire.splice(i, 1);
      sessions[packet!.to]!.receive(packet!.bytes);
    }
  };
  const pads = (player: number, frame: number): PadInput => ({
    buttons:
      (Math.imul(Math.floor(frame / 5) + player * 31, 2654435) >>> 8) & 0xfff,
    sticks: 0,
  });
  return { cores, sessions, desyncs, deliver, pads, tick: () => now++ };
}

function play(frames: number, link: Link, options = {}) {
  const game = pair(link, options);
  const { sessions, deliver, pads } = game;
  while (sessions.some((s) => s.stats.frame < frames)) {
    game.tick();
    deliver();
    for (const [player, session] of sessions.entries()) {
      if (session.stats.frame < frames) {
        session.advance(pads(player, session.stats.frame));
      }
    }
    if (sessions[0]!.stats.stalls > frames * 20) throw new Error("Stuck");
  }
  return game;
}

describe("RollbackSession", () => {
  it("settles on a frame no guess went into", () => {
    const { cores, sessions, pads } = pair({ delay: 1000 });
    const start = cores[0]!.value;
    for (let f = 0; f < 5; f++) sessions[0]!.advance(pads(0, f));
    expect(cores[0]!.value).not.toBe(start);
    sessions[0]!.settle();
    expect(cores[0]!.value).toBe(start);
  });

  it("runs the local input in the frame it was pressed", () => {
    const { cores, sessions, pads } = pair({ delay: 6 });
    const seen: number[] = [];
    const setInput = cores[0]!.setInput.bind(cores[0]);
    cores[0]!.setInput = (player, input) => {
      if (player === 0) seen.push(input.buttons);
      setInput(player, input);
    };
    for (let f = 0; f < 5; f++) sessions[0]!.advance(pads(0, f));
    expect(seen).toEqual([0, 1, 2, 3, 4].map((f) => pads(0, f).buttons));
  });

  it.each([
    ["a perfect line", { delay: 0 }],
    ["30 ms", { delay: 1, jitter: 1 }],
    ["80 ms", { delay: 3, jitter: 2, loss: 0.02 }],
    ["150 ms", { delay: 5, jitter: 3, loss: 0.05 }],
    ["150 ms with heavy loss", { delay: 5, jitter: 4, loss: 0.3 }],
  ])("keeps both machines identical over %s", (_name, link) => {
    const { sessions, desyncs } = play(3000, link);
    expect(desyncs).toEqual([]);
    for (const { stats } of sessions) {
      expect(stats.checked).toBeGreaterThan(40);
      expect(stats.checked).toBeLessThanOrEqual(3000 / 60);
    }
  });

  it("stays identical with an input delay", () => {
    const { desyncs, sessions } = play(1200, { delay: 3 }, { inputDelay: 2 });
    expect(desyncs).toEqual([]);
    expect(sessions[0]!.stats.checked).toBeGreaterThan(10);
  });

  it("shows every frame once, however often it is replayed", () => {
    const { cores, sessions } = play(600, { delay: 4 });
    expect(cores[0]!.shown).toBe(600);
    expect(cores[0]!.runs).toBe(600 + sessions[0]!.stats.replayed);
    expect(sessions[0]!.stats.deepest).toBeLessThanOrEqual(12);
  });

  it("notices when the two machines disagree", () => {
    const { sessions, cores, desyncs, tick, deliver, pads } = pair({
      delay: 1,
    });
    for (let f = 0; f < 300; f++) {
      tick();
      deliver();
      if (f === 100) cores[1]!.value ^= 1;
      for (const [p, s] of sessions.entries())
        s.advance(pads(p, s.stats.frame));
    }
    expect(desyncs.length).toBeGreaterThan(0);
    expect(desyncs[0]).toBe(120);
  });

  it("waits for a silent peer, then carries on", () => {
    const { sessions, tick, deliver, pads, desyncs } = pair({ delay: 1 });
    for (let f = 0; f < 40; f++)
      sessions[0]!.advance(pads(0, sessions[0]!.stats.frame));
    expect(sessions[0]!.stats.frame).toBe(12);
    for (let f = 0; f < 400; f++) {
      tick();
      deliver();
      for (const [p, s] of sessions.entries())
        s.advance(pads(p, s.stats.frame));
    }
    expect(sessions[0]!.stats.frame).toBeGreaterThan(380);
    expect(desyncs).toEqual([]);
  });

  it("shows both sides the same machine at the same settled frames", () => {
    const seen = new Map<FakeCore, [number, number][]>();
    const { cores, desyncs } = play(
      900,
      { delay: 5, jitter: 3, loss: 0.05 },
      {
        onSettled: (frame: number, core: FakeCore) => {
          seen.set(core, [...(seen.get(core) ?? []), [frame, core.value]]);
        },
      },
    );
    const [ours, theirs] = cores.map((core) => seen.get(core)!);
    const shared = Math.min(ours!.length, theirs!.length);
    expect(shared).toBeGreaterThan(10);
    expect(ours!.slice(0, shared)).toEqual(theirs!.slice(0, shared));
    expect(desyncs).toEqual([]);
  });

  it("reads the newest settled frame on demand, then stands in the present again", () => {
    const { sessions, cores, tick, deliver, pads, desyncs } = pair({
      delay: 4,
    });
    const step = () => {
      tick();
      deliver();
      for (const [p, s] of sessions.entries())
        s.advance(pads(p, s.stats.frame));
    };
    for (let f = 0; f < 90; f++) step();
    let at = -1;
    sessions[0]!.atSettled((frame) => {
      at = frame;
      cores[0]!.value ^= 1; // What is done to a settled frame must not leak out.
    });
    expect(at).toBeLessThan(sessions[0]!.stats.frame);
    expect(at).toBeGreaterThan(sessions[0]!.stats.frame - 12);
    for (let f = 0; f < 200; f++) step();
    expect(desyncs).toEqual([]);
  });

  it("plays on around an empty seat", () => {
    const core = new FakeCore();
    const session = new RollbackSession({
      core,
      players: 2,
      localPlayer: 0,
      vacant: [1],
      send: () => {},
    });
    for (let f = 0; f < 300; f++) {
      expect(session.advance({ buttons: f & 3, sticks: 0 })).toBe("ran");
    }
    expect(session.stats.rollbacks).toBe(0);
  });

  it("tells the side that runs ahead to slow down", () => {
    const { sessions, tick, deliver, pads } = pair({ delay: 2 });
    for (let f = 0; f < 4; f++) sessions[0]!.advance(pads(0, f));
    for (let f = 0; f < 200; f++) {
      tick();
      deliver();
      for (const [p, s] of sessions.entries())
        s.advance(pads(p, s.stats.frame));
    }
    expect(sessions[0]!.skew()).toBeGreaterThan(1);
    expect(sessions[1]!.skew()).toBeLessThan(-1);
  });
});

describe("packets", () => {
  const packet = {
    player: 1,
    frame: 900,
    needs: [880, 901],
    start: 895,
    inputs: [
      { buttons: 0x801, sticks: 0x7f80ff01 },
      { buttons: 0, sticks: 0 },
    ],
    check: { frame: 840, hash: 0xdeadbeef },
  };

  it("survive the round trip", () => {
    expect(decodePacket(encodePacket(packet), 2)).toEqual(packet);
    const bare = { ...packet, check: null, inputs: [] };
    expect(decodePacket(encodePacket(bare), 2)).toEqual(bare);
  });

  it("are refused when cut short or from a player that does not exist", () => {
    const bytes = encodePacket(packet);
    expect(decodePacket(bytes.subarray(0, bytes.length - 1), 2)).toBeNull();
    expect(decodePacket(encodePacket({ ...packet, player: 2 }), 2)).toBeNull();
    expect(decodePacket(new Uint8Array(0), 2)).toBeNull();
  });
});
