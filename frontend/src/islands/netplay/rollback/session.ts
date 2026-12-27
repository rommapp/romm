import {
  MAX_PACKET_INPUTS,
  NEUTRAL,
  decodePacket,
  encodePacket,
  sameInput,
  type PadInput,
} from "./protocol";

/** What a session needs from an emulator core. */
export interface RollbackCore {
  setInput(player: number, input: PadInput): void;
  /** Runs one frame; one that is not shown leaves picture and sound alone. */
  run(show: boolean): void;
  save(slot: number): void;
  load(slot: number): void;
  hash(slot: number): number;
}

export interface SessionOptions {
  core: RollbackCore;
  players: number;
  localPlayer: number;
  send: (bytes: Uint8Array<ArrayBuffer>) => void;
  /** Frames the local input is held back; 0 answers like single player. */
  inputDelay?: number;
  /** How far the game may run ahead of the slowest peer's input. */
  maxRollback?: number;
  onDesync?: (frame: number) => void;
  /** Seats nobody sits in, which hold no buttons. */
  vacant?: readonly number[];
  /** Called at every checked frame, on the same frames for everyone, with the machine standing at its start. */
  onSettled?: (frame: number) => void;
}

export interface SessionStats {
  frame: number;
  /** Frames run on a guess so far, the depth of the next rewind at worst. */
  ahead: number;
  rollbacks: number;
  replayed: number;
  deepest: number;
  stalls: number;
  checked: number;
  desyncs: number;
}

/** What one call to `advance` did. */
export type Advance = "ran" | "stalled";

const CHECK_INTERVAL = 60;
const DEFAULT_MAX_ROLLBACK = 12;
/** Past any frame a session reaches, for a seat that owes no input. */
const NEVER_MISSING = 0xfffffffe;
/** Kept past the rewind window, for peers that are still behind. */
const HISTORY = 256;
const SKEW_SMOOTHING = 0.05;

/**
 * Keeps two or more copies of a game in step by exchanging only inputs.
 *
 * A frame runs at once on a guess of what the others hold. When the real input
 * differs, the session rewinds to that frame and replays up to the present.
 */
export class RollbackSession {
  readonly stats: SessionStats = {
    frame: 0,
    ahead: 0,
    rollbacks: 0,
    replayed: 0,
    deepest: 0,
    stalls: 0,
    checked: 0,
    desyncs: 0,
  };

  private readonly core: RollbackCore;
  private readonly players: number;
  private readonly local: number;
  private readonly inputDelay: number;
  private readonly maxRollback: number;
  private readonly send: SessionOptions["send"];
  private readonly onDesync: ((frame: number) => void) | undefined;
  private readonly onSettled: ((frame: number) => void) | undefined;
  /** The other players, without the vacant seats. */
  private readonly peers: number[];

  private frame = 0;
  /** Real inputs by player, then by frame. */
  private readonly real: Map<number, PadInput>[];
  /** What each frame last ran with, by player. */
  private readonly used: Map<number, PadInput>[];
  /** The first frame whose real input is unknown, by player. */
  private readonly known: number[];
  /** What each peer last said it needs from this player. */
  private readonly needed: number[];
  private rewindTo = Infinity;

  private readonly peerFrame: number[];
  private readonly peerSkew: number[];
  private readonly peerChecks: Map<number, number>[];
  /** The last frame compared, since every packet repeats the peer's check. */
  private readonly compared: number[];
  private readonly ownChecks = new Map<number, number>();
  private nextCheck = CHECK_INTERVAL;
  private lastCheck: { frame: number; hash: number } | null = null;

  constructor(options: SessionOptions) {
    this.core = options.core;
    this.players = options.players;
    this.local = options.localPlayer;
    this.inputDelay = options.inputDelay ?? 0;
    this.maxRollback = options.maxRollback ?? DEFAULT_MAX_ROLLBACK;
    this.send = options.send;
    this.onDesync = options.onDesync;
    this.onSettled = options.onSettled;
    const vacant = new Set(options.vacant);
    const perPlayer = <T>(make: () => T) =>
      Array.from({ length: this.players }, make);
    this.real = perPlayer(() => new Map<number, PadInput>());
    this.used = perPlayer(() => new Map<number, PadInput>());
    // Frames before the delay runs out are neutral on every side.
    this.known = Array.from({ length: this.players }, (_, p) =>
      vacant.has(p) ? NEVER_MISSING : this.inputDelay,
    );
    this.peers = Array.from({ length: this.players }, (_, p) => p).filter(
      (p) => p !== this.local && !vacant.has(p),
    );
    this.needed = perPlayer(() => this.inputDelay);
    this.peerFrame = perPlayer(() => 0);
    this.peerSkew = perPlayer(() => 0);
    this.compared = perPlayer(() => 0);
    this.peerChecks = perPlayer(() => new Map<number, number>());
    for (const inputs of this.real) {
      for (let f = 0; f < this.inputDelay; f++) inputs.set(f, NEUTRAL);
    }
  }

  /** The state slots a core must offer. */
  static slots(maxRollback = DEFAULT_MAX_ROLLBACK): number {
    return maxRollback + 2;
  }

  /**
   * Runs the next frame with `input` held by the local player.
   *
   * Returns:
   *   "stalled" when the peers are too far behind to run on.
   */
  advance(input: PadInput): Advance {
    this.replay();
    if (this.frame - this.settled() >= this.maxRollback) {
      this.stats.stalls++;
      // Repeats the inputs, or two peers that lost each other's last packet would wait forever.
      this.sendInputs();
      return "stalled";
    }
    const target = this.frame + this.inputDelay;
    this.real[this.local]!.set(target, input);
    this.known[this.local] = target + 1;
    this.runFrame(true);
    this.checkSettled();
    this.prune();
    this.sendInputs();
    this.stats.frame = this.frame;
    this.stats.ahead = this.frame - this.settled();
    return "ran";
  }

  receive(bytes: Uint8Array): void {
    const packet = decodePacket(bytes, this.players);
    if (!packet || !this.peers.includes(packet.player)) return;
    const { player } = packet;
    const inputs = this.real[player]!;
    for (const [i, input] of packet.inputs.entries()) {
      const f = packet.start + i;
      // A gap waits for the packet that fills it, since the known run must be whole.
      if (f !== this.known[player]) continue;
      inputs.set(f, input);
      this.known[player] = f + 1;
      const guess = this.used[player]!.get(f);
      if (f < this.frame && guess && !sameInput(guess, input)) {
        this.rewindTo = Math.min(this.rewindTo, f);
      }
    }
    this.needed[player] = Math.max(
      this.needed[player]!,
      Math.min(packet.needs[this.local]!, this.known[this.local]!),
    );
    if (packet.frame > this.peerFrame[player]!) {
      this.peerFrame[player] = packet.frame;
      const theirLead = packet.frame - packet.needs[this.local]!;
      const ourLead = this.frame - this.known[player]!;
      const skew = (ourLead - theirLead) / 2;
      this.peerSkew[player] =
        this.peerSkew[player]! +
        (skew - this.peerSkew[player]!) * SKEW_SMOOTHING;
    }
    if (packet.check && packet.check.frame > this.compared[player]!) {
      this.peerChecks[player]!.set(packet.check.frame, packet.check.hash);
      this.compareChecks();
    }
  }

  /** How many frames this side runs ahead of the furthest behind peer; negative when it trails. */
  skew(): number {
    let most = -Infinity;
    for (const p of this.peers) most = Math.max(most, this.peerSkew[p]!);
    return Number.isFinite(most) ? most : 0;
  }

  /** Runs `read` with the machine standing at the newest frame no later input can change. */
  atSettled(read: (frame: number) => void): void {
    this.replay();
    this.standAt(this.settled(), read);
  }

  /** Leaves the machine at the newest settled frame, for a session that ends. */
  settle(): void {
    this.replay();
    const frame = this.settled();
    if (frame < this.frame) this.core.load(this.slot(frame));
  }

  private standAt(frame: number, read: (frame: number) => void): void {
    if (frame >= this.frame) {
      read(frame);
      return;
    }
    // The present has no saved state until it runs, so its slot is free to hold it.
    const present = this.slot(this.frame);
    this.core.save(present);
    this.core.load(this.slot(frame));
    read(frame);
    this.core.load(present);
  }

  /** The first frame some player's real input is still missing for. */
  private settled(): number {
    let first = Infinity;
    for (const p of this.peers) first = Math.min(first, this.known[p]!);
    return Math.min(first, this.frame);
  }

  private slot(frame: number): number {
    return frame % RollbackSession.slots(this.maxRollback);
  }

  private inputFor(player: number, frame: number): PadInput {
    const real = this.real[player]!.get(frame);
    if (real) return real;
    // Held buttons usually stay held, so the last known input is the best guess.
    return this.real[player]!.get(this.known[player]! - 1) ?? NEUTRAL;
  }

  private runFrame(show: boolean): void {
    this.core.save(this.slot(this.frame));
    for (let p = 0; p < this.players; p++) {
      const input = this.inputFor(p, this.frame);
      this.used[p]!.set(this.frame, input);
      this.core.setInput(p, input);
    }
    this.core.run(show);
    this.frame++;
  }

  private replay(): void {
    if (this.rewindTo >= this.frame) {
      this.rewindTo = Infinity;
      return;
    }
    const present = this.frame;
    const depth = present - this.rewindTo;
    this.core.load(this.slot(this.rewindTo));
    this.frame = this.rewindTo;
    this.rewindTo = Infinity;
    while (this.frame < present) this.runFrame(false);
    this.stats.rollbacks++;
    this.stats.replayed += depth;
    this.stats.deepest = Math.max(this.stats.deepest, depth);
  }

  /** Hashes a state no later input can change, for peers to compare. */
  private checkSettled(): void {
    const settled = this.settled();
    // The slot of a frame older than the window has been written over.
    while (this.nextCheck <= settled && this.nextCheck < this.frame) {
      const frame = this.nextCheck;
      this.nextCheck += CHECK_INTERVAL;
      if (this.rewindTo < frame) {
        this.nextCheck = frame;
        return;
      }
      if (this.frame - frame > this.maxRollback) continue;
      const hash = this.core.hash(this.slot(frame)) >>> 0;
      this.ownChecks.set(frame, hash);
      this.lastCheck = { frame, hash };
      this.compareChecks();
      if (this.onSettled) this.standAt(frame, this.onSettled);
    }
  }

  private compareChecks(): void {
    for (const [player, checks] of this.peerChecks.entries()) {
      if (player === this.local) continue;
      for (const [frame, hash] of checks) {
        const own = this.ownChecks.get(frame);
        if (own === undefined) continue;
        checks.delete(frame);
        this.compared[player] = Math.max(this.compared[player]!, frame);
        this.stats.checked++;
        if (own !== hash) {
          this.stats.desyncs++;
          this.onDesync?.(frame);
        }
      }
    }
  }

  private sendInputs(): void {
    let start = this.known[this.local]!;
    for (const p of this.peers) start = Math.min(start, this.needed[p]!);
    const inputs: PadInput[] = [];
    const end = Math.min(this.known[this.local]!, start + MAX_PACKET_INPUTS);
    for (let f = start; f < end; f++) {
      inputs.push(this.real[this.local]!.get(f) ?? NEUTRAL);
    }
    this.send(
      encodePacket({
        player: this.local,
        frame: this.frame,
        needs: this.known,
        start,
        inputs,
        check: this.lastCheck,
      }),
    );
  }

  private prune(): void {
    const old = this.frame - HISTORY;
    if (old < 0) return;
    for (let p = 0; p < this.players; p++) {
      this.real[p]!.delete(old);
      this.used[p]!.delete(old);
    }
    this.ownChecks.delete(old);
  }
}
