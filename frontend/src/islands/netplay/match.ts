import {
  PEER_PROTOCOL,
  decodeMessage,
  encodeMessage,
  type GameTag,
  type Hello,
  type Launch,
  type PeerMessage,
} from "./messages";
import { pack, unpack } from "./pack";
import { FrameClock } from "./rollback/clock";
import type { Machine } from "./rollback/core";
import type { PadInput } from "./rollback/protocol";
import { RollbackSession, type SessionStats } from "./rollback/session";
import { SavePact } from "./savePact";
import type { Path } from "./transport";

/** The lines to the other players, as a match uses them. */
export interface Lines {
  post(peer: string, message: Uint8Array): void;
  sendInput(bytes: Uint8Array): void;
  path(peer: string): Path;
  rtt(peer: string): number | null;
}

export type Phase = "lobby" | "loading" | "playing" | "syncing" | "ended";

/** Why a match cannot go on. */
export type EndReason =
  /** The core refused the game, here or at a peer. */
  | "refused"
  /** The machines came up different although build and game match. */
  | "unlike"
  /** The games kept drifting apart after being joined again. */
  | "unstable";

/** What keeps a player in the lobby from starting. */
export type Mismatch = "protocol" | "core" | "game" | "loading" | "unready";

type Saves = (Uint8Array<ArrayBuffer> | null)[];

export interface MatchOptions {
  self: string;
  /** Whether each seat has a machine and a cartridge of its own, joined by a cable. */
  link: boolean;
  core: string;
  build: string;
  lines: Lines;
  /** Boots a machine for this launch; `games` holds the cartridge of each seat. */
  boot: (
    games: GameTag[],
    seat: number,
    launch: Pick<Launch, "options" | "clock">,
  ) => Promise<Machine>;
  onChange: () => void;
  /** Called after each shown frame, to play its sound. */
  onFrame?: (machine: Machine) => void;
  /** Called with this player's own save once both sides of a link agreed on it. */
  onLinkSave?: (save: Uint8Array<ArrayBuffer>) => void;
  onResync?: () => void;
  now?: () => number;
}

const FRAME_MS = 1000 / 60;
const MIN_ROLLBACK = 12;
const MAX_ROLLBACK = 30;
/** States kept for rewinding may take this much memory at most. */
const MAX_STATE_BYTES = 256 * 1024 * 1024;
/** More than the battery save of any cartridge in a launch. */
const MAX_SAVE_BYTES = 1024 * 1024;
const RESYNC_WINDOW_MS = 60_000;
const MAX_RESYNCS = 5;
/** Launch numbers carry the seat that made them, so two at once never tie. */
const SEATS = 4;
/** Launches whose answers are kept, as a peer's answer can come before the launch. */
const MAX_LAUNCHES = 16;

const isWithin = (value: unknown, low: number, high: number) =>
  Number.isSafeInteger(value) && low <= Number(value) && Number(value) <= high;

/** Whether a peer's launch holds values this side can act on. */
function isSound(launch: Launch): boolean {
  const { generation, seats, clock, maxRollback, stateSize, saveSizes } =
    launch;
  return (
    isWithin(generation, 1, 0x7fffffff) &&
    Array.isArray(seats) &&
    isWithin(seats.length, 1, SEATS) &&
    seats.every((id) => id === null || typeof id === "string") &&
    Number.isSafeInteger(clock) &&
    isWithin(maxRollback, 1, MAX_ROLLBACK) &&
    (stateSize === null || isWithin(stateSize, 0, MAX_STATE_BYTES)) &&
    Array.isArray(saveSizes) &&
    saveSizes.length <= SEATS &&
    saveSizes.every(
      (size) => size === null || isWithin(size, 0, MAX_SAVE_BYTES),
    )
  );
}

/** The bytes a launch with a running state unpacks to, once its state fits the machine. */
function unpackedSize(
  { stateSize, saveSizes }: Launch,
  machine: Machine,
): number {
  if (stateSize !== machine.stateSize) {
    throw new Error("The launch does not fit this machine");
  }
  return saveSizes.reduce<number>((sum, size) => sum + (size ?? 0), stateSize);
}

/** Loads what a launch carries, and keeps it as the first frame. */
function restore(
  machine: Machine,
  { stateSize, saveSizes }: Launch,
  body: Uint8Array,
): void {
  let at = stateSize ?? 0;
  machine.setSaves(
    saveSizes.map((size) => {
      if (size === null) return null;
      at += size;
      return body.slice(at - size, at);
    }),
  );
  // Everyone loads the same bytes, whoever sent them, so nothing a state leaves out stays behind.
  if (stateSize !== null) machine.setState(0, body.subarray(0, stateSize));
  machine.save(0);
}

/** Agrees with the peers on a machine, runs it in step, and joins it again when it drifts. */
export class Match {
  phase: Phase = "lobby";
  ended: EndReason | null = null;
  seats: (string | null)[] = [];
  pausedBy: string | null = null;
  ready = false;
  machine: Machine | null = null;
  /** Whether the running game started from this player's save. */
  ownsSave = false;

  private readonly options: MatchOptions;
  private readonly now: () => number;
  private readonly pact: SavePact;
  private players: string[] = [];
  private readonly hellos = new Map<string, Hello>();
  private readonly peerSaves = new Map<
    string,
    Uint8Array<ArrayBuffer> | null
  >();
  private readonly left = new Set<string>();
  private game: GameTag | null = null;
  private save: Uint8Array<ArrayBuffer> | null = null;
  private generation = 0;
  private launch: Launch | null = null;
  private readonly launched = new Map<number, Map<string, number>>();
  private session: RollbackSession | null = null;
  private clock: FrameClock | null = null;
  private drifted = false;
  private resyncs: number[] = [];

  constructor(options: MatchOptions) {
    this.options = options;
    this.now = options.now ?? (() => performance.now());
    this.pact = new SavePact({
      send: (message) => this.tell(message),
      store: (saves) => {
        const save = saves[this.seat];
        if (save) options.onLinkSave?.(save);
      },
    });
  }

  get seat(): number {
    return this.seats.indexOf(this.options.self);
  }

  get stats(): SessionStats | null {
    return this.session?.stats ?? null;
  }

  /** Whoever starts the game: the first player in the room. */
  get host(): string | null {
    return this.players[0] ?? null;
  }

  /** Whether a link save still waits for the other side's word. */
  get savePending(): boolean {
    return this.options.link && this.pact.pending;
  }

  /** Seated players this side does not hear from. */
  get missing(): string[] {
    return this.seats.filter(
      (id): id is string =>
        id !== null &&
        id !== this.options.self &&
        (this.left.has(id) || this.options.lines.path(id) === "silent"),
    );
  }

  /** Whether a peer left for good, rather than losing the server. */
  saidGoodbye(peer: string): boolean {
    return this.left.has(peer);
  }

  hasLeft(peer: string): boolean {
    return this.left.has(peer) || !this.players.includes(peer);
  }

  /** The players in the room, in seat order. */
  setPlayers(players: string[]): void {
    const { self } = this.options;
    const fresh = players.filter(
      (id) => id !== self && !this.players.includes(id),
    );
    this.players = players;
    for (const id of fresh) {
      this.left.delete(id);
      this.sayHello(id);
    }
    this.seatNewcomer();
    this.options.onChange();
  }

  /** The cartridge and battery save this player brings. */
  setGame(game: GameTag, save: Uint8Array<ArrayBuffer> | null): void {
    this.game = game;
    this.save = save;
    this.sayHello();
  }

  setReady(ready: boolean): void {
    this.ready = ready;
    if (ready && this.options.link) {
      this.tell({ type: "save", present: !!this.save }, this.save ?? undefined);
    }
    this.sayHello();
    this.options.onChange();
  }

  /** The game a peer loaded, once it said so. */
  gameOf(player: string): GameTag | null {
    if (player === this.options.self) return this.game;
    return this.hellos.get(player)?.game ?? null;
  }

  /** What keeps `player` from starting, or null when nothing does. */
  mismatch(player: string): Mismatch | null {
    if (player === this.options.self) {
      if (!this.game) return "loading";
      return this.ready || this.host === player ? null : "unready";
    }
    const hello = this.hellos.get(player);
    if (!hello) return "loading";
    if (hello.protocol !== PEER_PROTOCOL) return "protocol";
    const { core, build, link } = this.options;
    if (hello.core !== core || hello.build !== build) return "core";
    if (!hello.game) return "loading";
    if (!link && this.game && hello.game.hash !== this.game.hash) return "game";
    return hello.ready || this.host === player ? null : "unready";
  }

  canStart(): boolean {
    return (
      this.phase === "lobby" &&
      this.host === this.options.self &&
      this.players.length >= 2 &&
      (!this.options.link || this.players.length === 2) &&
      this.players.every((id) => this.mismatch(id) === null)
    );
  }

  /** Starts the game for everyone, from this player's save or each player's own. */
  start(options: Record<string, string>): void {
    if (!this.canStart()) return;
    const saves = this.options.link
      ? this.players.map((id) =>
          id === this.options.self
            ? this.save
            : (this.peerSaves.get(id) ?? null),
        )
      : [this.save];
    this.broadcastLaunch({
      seats: [...this.players],
      options,
      state: null,
      saves,
    });
  }

  /** Runs whatever frames are due, reading the pad just before each. */
  tick(now: number, read: () => PadInput): void {
    const { session, clock, machine } = this;
    if (this.phase !== "playing" || !session || !clock || !machine) return;
    if (this.pausedBy !== null) return;
    for (let due = clock.frames(now, session.skew()); due > 0; due--) {
      if (session.advance(read()) === "ran") this.options.onFrame?.(machine);
    }
    if (this.drifted) this.rejoin();
  }

  /** Looks again at who is here, after a line changed. */
  linesChanged(): void {
    this.seatNewcomer();
    this.options.onChange();
  }

  pause(paused: boolean): void {
    if (this.phase !== "playing" && this.phase !== "syncing") return;
    this.pausedBy = paused ? this.options.self : null;
    this.tell({ type: "pause", paused });
    this.options.onChange();
  }

  /** Empties the seats of the missing players and plays on without them. */
  dropMissing(): void {
    const { missing } = this;
    if (!missing.length || this.options.link) return;
    this.relaunch(
      this.seats.map((id) => (id && missing.includes(id) ? null : id)),
    );
  }

  /** Runs `read` on the machine at a frame no later input can change. */
  atSettled(read: (machine: Machine) => void): void {
    const { machine, session } = this;
    if (!machine) return;
    if (session) session.atSettled(() => read(machine));
    else read(machine);
  }

  leave(): void {
    this.tell({ type: "bye" });
    this.endSession();
    this.phase = "ended";
  }

  receiveInput(peer: string, bytes: Uint8Array): void {
    const { session } = this;
    if (!session || bytes.length < 2) return;
    const generation = (bytes[0]! << 8) | bytes[1]!;
    if (generation !== (this.generation & 0xffff)) return;
    // The seat a packet names must be the sender's own.
    if (this.seats[bytes[2]!] !== peer) return;
    session.receive(bytes.subarray(2));
  }

  receiveMessage(peer: string, bytes: Uint8Array<ArrayBuffer>): void {
    const decoded = decodeMessage(bytes);
    if (!decoded) return;
    const { message, body } = decoded;
    switch (message.type) {
      case "hello":
        this.hellos.set(peer, message);
        this.seatNewcomer();
        break;
      case "save":
        this.peerSaves.set(peer, message.present ? body.slice() : null);
        break;
      case "launch":
        this.receiveLaunch(peer, message, body);
        break;
      case "launched":
        this.countLaunched(message.generation, peer, message.hash);
        break;
      case "failed":
        if (message.generation === this.generation) this.end("refused");
        break;
      case "resync":
        if (message.generation === this.generation) this.rejoin();
        break;
      case "pause":
        this.pausedBy = message.paused ? peer : null;
        break;
      case "saves":
        this.pact.receive(message);
        break;
      case "bye":
        this.left.add(peer);
        break;
    }
    this.options.onChange();
  }

  private tell(message: PeerMessage, body?: Uint8Array): void {
    const bytes = encodeMessage(message, body);
    // A seated player whose server connection dropped may still have a direct line.
    for (const id of new Set([...this.players, ...this.seats])) {
      if (id && id !== this.options.self) this.options.lines.post(id, bytes);
    }
  }

  private sayHello(to?: string): void {
    const hello: Hello = {
      type: "hello",
      protocol: PEER_PROTOCOL,
      core: this.options.core,
      build: this.options.build,
      game: this.game,
      ready: this.ready,
      playing: this.phase !== "lobby",
    };
    if (to) this.options.lines.post(to, encodeMessage(hello));
    else this.tell(hello);
  }

  /** Whether a peer runs a game already, which a newcomer joins at once. */
  isRunning(): boolean {
    return [...this.hellos.values()].some(({ playing }) => playing);
  }

  private receiveLaunch(
    peer: string,
    launch: Launch,
    body: Uint8Array<ArrayBuffer>,
  ): void {
    if (!isSound(launch) || launch.generation <= this.generation) return;
    if (!this.mayLaunch(peer, launch)) return;
    const { self } = this.options;
    if (!this.leads || !launch.seats.includes(self)) {
      void this.follow(launch, body, launch.stateSize !== null);
      return;
    }
    // Following would store the peer's state as this player's save, so everyone
    // goes on from this machine instead, without whoever the peer dropped.
    if (!this.machine || this.isOver()) return;
    this.generation = launch.generation;
    this.relaunch(
      this.seats.map((id, seat) =>
        id === self || launch.seats[seat] === id ? id : null,
      ),
    );
  }

  /** Whether the running game is this player's to hand out: exactly one player's is. */
  private get leads(): boolean {
    return this.options.link ? this.seat === 0 : this.ownsSave;
  }

  private mayLaunch(peer: string, launch: Launch): boolean {
    if (this.seats.length) return this.seats.includes(peer);
    // Nobody joins a running link game, so there a state is never a first launch.
    return peer === this.host
      ? !this.options.link || launch.stateSize === null
      : !this.options.link && launch.stateSize !== null;
  }

  /** Drops the session with the machine at a frame no guess went into, so its save can be stored. */
  private endSession(): void {
    this.session?.settle();
    this.session = null;
  }

  /** The seated player who speaks for the game: the first one still here. */
  private authority(): string | null {
    const { missing } = this;
    return (
      this.seats.find((id) => id !== null && !missing.includes(id)) ?? null
    );
  }

  /** Gives an empty seat, or a new one, to a player who came into the room mid-game. */
  private seatNewcomer(): void {
    if (this.phase !== "playing" || this.options.link) return;
    if (this.authority() !== this.options.self) return;
    const newcomer = this.players.find(
      (id) =>
        !this.seats.includes(id) &&
        // The server lists a dropped player for a while, and nobody would answer.
        this.options.lines.path(id) !== "silent" &&
        this.mismatch(id) === null,
    );
    const { missing } = this;
    const at = this.seats.findIndex(
      (id) => id === null || missing.includes(id),
    );
    if (!newcomer) return;
    if (at >= 0) {
      this.relaunch(
        this.seats.map((id, seat) => (seat === at ? newcomer : id)),
      );
    } else if (this.seats.length < Math.min(SEATS, this.players.length)) {
      this.relaunch([...this.seats, newcomer]);
    }
  }

  /** Puts everyone back on one machine after a drift. */
  private rejoin(): void {
    this.drifted = false;
    if (this.phase !== "playing") return;
    const authority = this.authority();
    if (authority !== this.options.self) {
      this.phase = "syncing";
      this.options.onResync?.();
      if (authority) {
        this.options.lines.post(
          authority,
          encodeMessage({ type: "resync", generation: this.generation }),
        );
      }
      this.options.onChange();
      return;
    }
    const now = this.now();
    this.resyncs = this.resyncs.filter((at) => now - at < RESYNC_WINDOW_MS);
    this.resyncs.push(now);
    this.options.onResync?.();
    if (this.resyncs.length > MAX_RESYNCS) {
      this.tell({ type: "failed", generation: this.generation });
      this.end("unstable");
      return;
    }
    this.relaunch(this.seats);
  }

  /** Relaunches from this side's machine as it stood at a settled frame. */
  private relaunch(seats: (string | null)[]): void {
    const { machine, launch } = this;
    if (!machine || !launch) return;
    let state = new Uint8Array(0);
    let saves: Saves = [];
    const spare = RollbackSession.slots(launch.maxRollback);
    this.atSettled(() => {
      machine.save(spare);
      state = machine.state(spare);
      saves = machine.saves();
    });
    this.broadcastLaunch({ seats, options: launch.options, state, saves });
  }

  private broadcastLaunch(from: {
    seats: (string | null)[];
    options: Record<string, string>;
    state: Uint8Array<ArrayBuffer> | null;
    saves: Saves;
  }): void {
    const seat = from.seats.indexOf(this.options.self);
    const generation = (Math.floor(this.generation / SEATS) + 1) * SEATS + seat;
    const launch: Launch = {
      type: "launch",
      generation,
      seats: from.seats,
      options: from.options,
      clock: this.launch?.clock ?? Math.floor(Date.now() / 1000),
      maxRollback: this.rollbackWindow(from.seats),
      stateSize: from.state?.length ?? null,
      saveSizes: from.saves.map((save) => save?.length ?? null),
    };
    const parts = [from.state, ...from.saves].filter((part) => part !== null);
    const body = new Uint8Array(
      parts.reduce((sum, part) => sum + part.length, 0),
    );
    let at = 0;
    for (const part of parts) {
      body.set(part, at);
      at += part.length;
    }
    if (from.state) void this.sendState(launch, body);
    else this.tell(launch, body);
    void this.follow(launch, body);
  }

  private async sendState(
    launch: Launch,
    body: Uint8Array<ArrayBuffer>,
  ): Promise<void> {
    const packed = await pack(body);
    if (this.generation === launch.generation && !this.isOver()) {
      this.tell(launch, packed);
    }
  }

  /** Enough frames to cover the slowest line, as far as memory allows. */
  private rollbackWindow(seats: (string | null)[]): number {
    const rtts = seats.map((id) =>
      id && id !== this.options.self ? (this.options.lines.rtt(id) ?? 0) : 0,
    );
    const wanted = MIN_ROLLBACK + Math.ceil(Math.max(...rtts) / FRAME_MS);
    const size = this.machine?.slotSize;
    const fits = size ? Math.floor(MAX_STATE_BYTES / size) - 3 : MAX_ROLLBACK;
    return Math.max(4, Math.min(wanted, MAX_ROLLBACK, fits));
  }

  /**
   * Puts this side on the machine a launch describes.
   *
   * Args:
   *   packed: whether `body` came over the line, where a state travels packed.
   */
  private async follow(
    launch: Launch,
    body: Uint8Array<ArrayBuffer>,
    packed = false,
  ): Promise<void> {
    const { self, link } = this.options;
    const { generation } = launch;
    const first = this.launch === null;
    this.generation = generation;
    this.launch = launch;
    this.endSession();
    this.seats = launch.seats;
    this.phase = first ? "loading" : "syncing";
    if (first && launch.stateSize === null) {
      this.ownsSave = !link && launch.seats[0] === self;
    }
    if (this.seat < 0) {
      this.end(null);
      return;
    }
    this.options.onChange();
    try {
      this.machine ??= await this.options.boot(
        this.cartridges(),
        this.seat,
        launch,
      );
      if (packed) body = await unpack(body, unpackedSize(launch, this.machine));
      // A newer launch came in while the machine booted.
      if (this.generation !== generation || this.isOver()) return;
      restore(this.machine, launch, body);
    } catch (error) {
      console.error("Starting the netplay core failed", error);
      this.tell({ type: "failed", generation });
      this.end("refused");
      return;
    }
    const { machine } = this;
    const hash = machine.hash(0) >>> 0;
    if (link && launch.stateSize === null) this.pact.begin(machine.saves());
    this.tell({ type: "launched", generation, hash });
    this.countLaunched(generation, self, hash);
    this.sayHello();
  }

  private isOver(): boolean {
    return this.phase === "ended";
  }

  private cartridges(): GameTag[] {
    const owners = this.options.link ? this.seats : [this.options.self];
    return owners.map((id) => {
      const game = id && this.gameOf(id);
      if (!game) throw new Error("A player has no game loaded");
      return game;
    });
  }

  private countLaunched(
    generation: number,
    player: string,
    hash: number,
  ): void {
    let hashes = this.launched.get(generation);
    if (!hashes) {
      if (this.launched.size >= MAX_LAUNCHES) {
        this.launched.delete(Math.min(...this.launched.keys()));
      }
      this.launched.set(generation, (hashes = new Map()));
    }
    hashes.set(player, hash);
    if (generation !== this.generation || this.session || this.isOver()) return;
    const seated = this.seats.filter((id): id is string => id !== null);
    if (!seated.every((id) => hashes.has(id))) return;
    if (new Set(seated.map((id) => hashes.get(id))).size > 1) {
      this.end("unlike");
      return;
    }
    this.begin();
  }

  private begin(): void {
    const { machine, launch, generation, seat } = this;
    if (!machine || !launch) return;
    for (const old of this.launched.keys()) {
      if (old <= generation) this.launched.delete(old);
    }
    this.drifted = false;
    this.session = new RollbackSession({
      core: machine,
      players: this.seats.length,
      localPlayer: seat,
      maxRollback: launch.maxRollback,
      vacant: this.seats.flatMap((id, i) => (id === null ? [i] : [])),
      onDesync: () => (this.drifted = true),
      ...(this.options.link
        ? {
            onSettled: (frame) =>
              this.pact.offer(generation, frame, machine.saves()),
          }
        : {}),
      send: (packet) => {
        const bytes = new Uint8Array(packet.length + 2);
        bytes[0] = generation >>> 8;
        bytes[1] = generation;
        bytes.set(packet, 2);
        this.options.lines.sendInput(bytes);
      },
    });
    this.clock = new FrameClock(machine.fps);
    this.phase = "playing";
    this.seatNewcomer();
    this.options.onChange();
  }

  private end(reason: EndReason | null): void {
    this.phase = "ended";
    this.ended = reason;
    this.endSession();
    this.options.onChange();
  }
}
