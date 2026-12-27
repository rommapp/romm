import { describe, expect, it, vi } from "vitest";
import { Match } from "./match";
import { encodeMessage } from "./messages";
import { pack } from "./pack";
import type { Machine } from "./rollback/core";
import type { PadInput } from "./rollback/protocol";
import type { Path } from "./transport";

/** A machine whose whole past shows in one number, with a battery save the A button bumps. */
class FakeMachine implements Machine {
  readonly fps = 60;
  readonly sampleRate = 48000;
  readonly aspect = 1;
  readonly stateSize = 8;
  readonly slotSize = 8;
  value = 1;
  batteries: number[];
  private readonly held: PadInput[] = [];
  private readonly slots: Uint8Array<ArrayBuffer>[] = [];

  constructor(cartridges = 1) {
    this.batteries = Array.from({ length: cartridges }, () => 0);
  }
  setInput(player: number, input: PadInput) {
    this.held[player] = input;
  }
  run() {
    for (const [player, { buttons }] of this.held.entries()) {
      this.value = (Math.imul(this.value ^ buttons, 16777619) + 7) >>> 0;
      if (buttons === 256) {
        const at = player % this.batteries.length;
        this.batteries[at] = this.batteries[at]! + 1;
      }
    }
  }
  private pack() {
    const view = new DataView(new ArrayBuffer(8));
    view.setUint32(0, this.value);
    this.batteries.forEach((b, i) => view.setUint16(4 + i * 2, b));
    return new Uint8Array(view.buffer);
  }
  save(slot: number) {
    this.slots[slot] = this.pack();
  }
  load(slot: number) {
    const view = new DataView(this.slots[slot]!.slice().buffer);
    this.value = view.getUint32(0);
    this.batteries = this.batteries.map((_, i) => view.getUint16(4 + i * 2));
  }
  /** A drift no rewind undoes. */
  corrupt() {
    this.value ^= 1;
    for (const slot of this.slots) if (slot) slot[3]! ^= 1;
  }
  hash(slot: number) {
    return this.slots[slot]!.reduce(
      (hash, byte) => Math.imul(hash ^ byte, 16777619) >>> 0,
      7,
    );
  }
  state(slot: number) {
    return this.slots[slot]!.slice();
  }
  setState(slot: number, bytes: Uint8Array) {
    this.slots[slot] = bytes.slice() as Uint8Array<ArrayBuffer>;
    this.load(slot);
  }
  saves() {
    return this.batteries.map((battery) => Uint8Array.of(battery));
  }
  setSaves(saves: readonly (Uint8Array | null)[]) {
    saves.forEach((save, i) => {
      if (save) this.batteries[i] = save[0]!;
    });
  }
  picture() {
    return null;
  }
  sound() {
    return new Int16Array(0);
  }
  close() {}
}

const NEUTRAL = { buttons: 0, sticks: 0 };
const DELAY = 3;

/** Players of one room in one process, their lines three frames long. */
class Room {
  readonly matches = new Map<string, Match>();
  readonly machines = new Map<string, FakeMachine>();
  readonly resyncs: string[] = [];
  readonly linkSaves = new Map<string, number[]>();
  readonly cut = new Set<string>();
  private wire: { at: number; to: string; go: () => void }[] = [];
  private frame = 0;
  private readonly link: boolean;

  constructor(ids: string[], link = false) {
    this.link = link;
    for (const id of ids) this.enter(id);
  }

  enter(
    id: string,
    { hash = "game", build = "b1", save = null as number | null } = {},
  ) {
    const send = (to: string, go: (match: Match) => void) => {
      if (this.cut.has(id) || this.cut.has(to)) return;
      this.wire.push({
        at: this.frame + DELAY,
        to,
        go: () => {
          const match = this.matches.get(to);
          if (match) go(match);
        },
      });
    };
    const match = new Match({
      self: id,
      link: this.link,
      core: "fake",
      build,
      now: () => this.frame * (1000 / 60),
      lines: {
        post: (to, bytes) =>
          send(to, (m) => m.receiveMessage(id, bytes.slice())),
        sendInput: (bytes) => {
          for (const to of this.matches.keys()) {
            if (to !== id) send(to, (m) => m.receiveInput(id, bytes));
          }
        },
        path: (peer): Path =>
          this.cut.has(peer) || !this.matches.has(peer) ? "silent" : "direct",
        rtt: () => 100,
      },
      boot: (games) => {
        const machine = new FakeMachine(games.length);
        this.machines.set(id, machine);
        return Promise.resolve(machine);
      },
      onChange: () => {},
      onResync: () => this.resyncs.push(id),
      onLinkSave: (bytes) =>
        this.linkSaves.set(id, [...(this.linkSaves.get(id) ?? []), bytes[0]!]),
    });
    this.matches.set(id, match);
    match.setGame(
      { romId: 1, files: [], hash },
      save === null ? null : Uint8Array.of(save),
    );
    for (const each of this.matches.values()) {
      each.setPlayers([...this.matches.keys()]);
    }
    return match;
  }

  exit(id: string) {
    this.matches.delete(id);
    for (const each of this.matches.values()) {
      each.setPlayers([...this.matches.keys()]);
      each.linesChanged();
    }
  }

  async run(
    frames: number,
    pad: (id: string, frame: number) => PadInput = () => NEUTRAL,
  ) {
    for (let i = 0; i < frames; i++) {
      this.frame++;
      const due = this.wire.filter(({ at }) => at <= this.frame);
      this.wire = this.wire.filter(({ at }) => at > this.frame);
      for (const { go } of due) go();
      await Promise.resolve();
      // A state is packed by the platform, which takes real time.
      if ([...this.matches.values()].some(({ phase }) => phase === "syncing")) {
        await new Promise((done) => setTimeout(done, 1));
      }
      for (const [id, match] of this.matches) {
        match.tick(this.frame * (1000 / 60), () => pad(id, this.frame));
      }
    }
  }

  async play(host: string) {
    for (const [id, match] of this.matches)
      if (id !== host) match.setReady(true);
    await this.run(10);
    this.matches.get(host)!.start({});
    await this.run(20);
  }
}

const mash = (id: string, frame: number): PadInput => ({
  buttons: (frame >> 2) % 5 === id.charCodeAt(0) % 5 ? 3 : 0,
  sticks: 0,
});

describe("Match", () => {
  it("starts once everyone holds the same game and is ready", async () => {
    const room = new Room(["a", "b", "c"]);
    const host = room.matches.get("a")!;
    await room.run(10);
    expect(host.canStart()).toBe(false);
    expect(host.mismatch("b")).toBe("unready");
    await room.play("a");
    await room.run(600, mash);
    for (const match of room.matches.values()) {
      expect(match.phase).toBe("playing");
      expect(match.stats!.checked).toBeGreaterThan(10);
      expect(match.stats!.desyncs).toBe(0);
    }
  });

  it("says when a player holds another version of the game or core", async () => {
    const room = new Room(["a"]);
    room.enter("b", { hash: "other" }).setReady(true);
    room.enter("c", { build: "b2" }).setReady(true);
    await room.run(10);
    const host = room.matches.get("a")!;
    expect(host.mismatch("b")).toBe("game");
    expect(host.mismatch("c")).toBe("core");
    expect(host.canStart()).toBe(false);
  });

  it("starts everyone from the host's save and leaves guests' alone", async () => {
    const room = new Room([]);
    room.enter("a", { save: 41 });
    room.enter("b", { save: 7 });
    await room.play("a");
    expect([...room.machines.values()].map((m) => m.batteries)).toEqual([
      [41],
      [41],
    ]);
    expect(room.matches.get("a")!.ownsSave).toBe(true);
    expect(room.matches.get("b")!.ownsSave).toBe(false);
  });

  it.each(["a", "b"])("joins the games again after %s drifts", async (id) => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    await room.run(100, mash);
    room.machines.get(id)!.corrupt();
    await room.run(200, mash);
    expect(new Set(room.resyncs)).toEqual(new Set(["a", "b"]));
    await room.run(600, mash);
    for (const match of room.matches.values()) {
      expect(match.phase).toBe("playing");
      expect(match.stats!.desyncs).toBe(0);
      expect(match.stats!.checked).toBeGreaterThan(8);
    }
  });

  it("gives up when the games keep drifting", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    for (let i = 0; i < 6; i++) {
      room.machines.get("b")!.corrupt();
      await room.run(200, mash);
    }
    expect(room.matches.get("a")!.ended).toBe("unstable");
    expect(room.matches.get("b")!.phase).toBe("ended");
  });

  it("waits for a silent player and carries on when they are back", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    await room.run(60, mash);
    room.cut.add("b");
    await room.run(120, mash);
    const host = room.matches.get("a")!;
    const stopped = host.stats!.frame;
    expect(host.missing).toEqual(["b"]);
    await room.run(60, mash);
    expect(host.stats!.frame).toBe(stopped);
    room.cut.delete("b");
    await room.run(200, mash);
    expect(host.missing).toEqual([]);
    expect(host.stats!.frame).toBeGreaterThan(stopped + 150);
    expect(host.stats!.desyncs).toBe(0);
  });

  it("hands an empty seat to whoever comes in, mid-game", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    await room.run(100, mash);
    room.matches.get("b")!.leave();
    room.exit("b");
    await room.run(10);
    const late = room.enter("d");
    await room.run(10);
    expect(late.isRunning()).toBe(true);
    late.setReady(true);
    await room.run(400, mash);
    expect(late.phase).toBe("playing");
    expect(late.seat).toBe(1);
    expect(late.stats!.checked).toBeGreaterThan(3);
    expect(late.stats!.desyncs).toBe(0);
  });

  it("adds a seat for a player who comes in while every seat is taken", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    await room.run(100, mash);
    const late = room.enter("c");
    await room.run(10);
    late.setReady(true);
    await room.run(400, mash);
    for (const match of room.matches.values()) {
      expect(match.seats).toEqual(["a", "b", "c"]);
      expect(match.phase).toBe("playing");
      expect(match.stats!.checked).toBeGreaterThan(3);
      expect(match.stats!.desyncs).toBe(0);
    }
  });

  it("refuses a state larger than the machine's", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const room = new Room(["a", "b"]);
    await room.play("a");
    const huge = await pack(new Uint8Array(100_000));
    const guest = room.matches.get("b")!;
    guest.receiveMessage(
      "a",
      encodeMessage(
        {
          type: "launch",
          generation: 1000,
          seats: ["a", "b"],
          options: {},
          clock: 0,
          maxRollback: 12,
          stateSize: 100_000,
          saveSizes: [],
        },
        huge,
      ),
    );
    await room.run(10);
    expect(guest.phase).toBe("ended");
    expect(room.machines.get("b")!.batteries).toEqual([0]);
  });

  /** A launch as a modified client could send it, carrying a save of its own. */
  async function forged(seats: (string | null)[], changes = {}) {
    const body = Uint8Array.of(0, 0, 0, 9, 0, 99, 0, 0, 99);
    return encodeMessage(
      {
        type: "launch",
        generation: 1001,
        seats,
        options: {},
        clock: 0,
        maxRollback: 12,
        stateSize: 8,
        saveSizes: [1],
        ...changes,
      },
      await pack(body),
    );
  }

  it("keeps the host's machine and save when a guest launches another", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    await room.run(100, mash);
    room.matches.get("a")!.receiveMessage("b", await forged(["a", "b"]));
    await room.run(300, mash);
    for (const [id, match] of room.matches) {
      expect(match.phase).toBe("playing");
      expect(match.stats!.desyncs).toBe(0);
      expect(room.machines.get(id)!.batteries).toEqual([0]);
    }
  });

  it("lets a guest drop a silent player from the host's game", async () => {
    const room = new Room(["a", "b", "c"]);
    await room.play("a");
    room.exit("c");
    await room.run(30);
    room.matches.get("b")!.dropMissing();
    await room.run(300, mash);
    for (const match of room.matches.values()) {
      expect(match.seats).toEqual(["a", "b", null]);
      expect(match.phase).toBe("playing");
      expect(match.stats!.desyncs).toBe(0);
    }
  });

  it.each([
    { maxRollback: 5000 },
    { generation: 1e300 },
    { seats: "ab" },
    { saveSizes: [-1] },
  ])("ignores a launch with %o", async (changes) => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    const guest = room.matches.get("b")!;
    guest.receiveMessage("a", await forged(["a", "b"], changes));
    await room.run(10);
    expect(guest.phase).toBe("playing");
  });

  it("plays on without a player who is gone", async () => {
    const room = new Room(["a", "b", "c"]);
    await room.play("a");
    await room.run(60, mash);
    room.exit("b");
    await room.run(60, mash);
    room.matches.get("a")!.dropMissing();
    await room.run(300, mash);
    for (const match of room.matches.values()) {
      expect(match.seats).toEqual(["a", null, "c"]);
      expect(match.stats!.frame).toBeGreaterThan(250);
      expect(match.stats!.desyncs).toBe(0);
    }
  });

  it("stops and resumes for everyone on a pause", async () => {
    const room = new Room(["a", "b"]);
    await room.play("a");
    const [a, b] = [...room.matches.values()];
    a!.pause(true);
    await room.run(20);
    const frame = b!.stats!.frame;
    expect(b!.pausedBy).toBe("a");
    await room.run(60);
    expect(b!.stats!.frame).toBe(frame);
    b!.pause(false);
    await room.run(60);
    expect(a!.stats!.frame).toBeGreaterThan(frame + 30);
  });

  it("plays on without a silent player the room still lists", async () => {
    const room = new Room(["a", "b", "c"]);
    await room.play("a");
    room.cut.add("c");
    await room.run(60);
    room.matches.get("a")!.dropMissing();
    await room.run(200, mash);
    for (const id of ["a", "b"]) {
      const match = room.matches.get(id)!;
      expect(match.seats).toEqual(["a", "b", null]);
      expect(match.phase).toBe("playing");
      expect(match.stats!.frame).toBeGreaterThan(60);
    }
    room.cut.delete("c");
    for (const match of room.matches.values()) match.linesChanged();
    await room.run(200, mash);
    expect(room.matches.get("a")!.seats).toEqual(["a", "b", "c"]);
    expect(room.matches.get("c")!.phase).toBe("playing");
  });
});

describe("Match over a link cable", () => {
  const trade = (from: number, to: number) => (_id: string, frame: number) => ({
    buttons: frame >= from && frame < to ? 256 : 0,
    sticks: 0,
  });

  it("boots both saves on both sides", async () => {
    const room = new Room([], true);
    room.enter("a", { save: 3, hash: "red" });
    room.enter("b", { save: 9, hash: "blue" });
    await room.play("a");
    for (const machine of room.machines.values()) {
      expect(machine.batteries).toEqual([3, 9]);
    }
  });

  it("stores each player's own save once both sides agree", async () => {
    const room = new Room(["a", "b"], true);
    await room.play("a");
    await room.run(100, trade(40, 60));
    await room.run(400);
    const [mine, theirs] = room.machines.get("a")!.batteries;
    expect(room.linkSaves.get("a")).toEqual([mine]);
    expect(room.linkSaves.get("b")).toEqual([theirs]);
    expect(room.matches.get("a")!.savePending).toBe(false);
  });

  it("stores nothing on either side while the line is cut", async () => {
    const room = new Room(["a", "b"], true);
    await room.play("a");
    await room.run(100, trade(40, 60));
    room.cut.add("b");
    await room.run(400);
    expect(room.linkSaves.size).toBe(0);
    expect(room.matches.get("a")!.savePending).toBe(true);
  });
});
