import type { Relay, Signal } from "@rommapp/netplay";
import { RoomRefused, type RoomPlayers } from "./contract";

// Socket.IO types its listeners this way, and each event has its own payload.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Listener = (...args: any[]) => void;

/** The slice of a Socket.IO client a room uses. */
export interface NetplaySocket {
  readonly id?: string | undefined;
  readonly connected: boolean;
  connect(): unknown;
  disconnect(): unknown;
  on(event: string, handler: Listener): unknown;
  off(event: string, handler: Listener): unknown;
  emit(event: string, ...args: unknown[]): unknown;
}

/** What a player brings into a room. */
export interface RoomTicket {
  gameId: number;
  core: string;
  /** The hash of the core build, which must match everyone else's. */
  build: string;
  playerName: string;
}

export interface OpenOptions {
  roomName: string;
  maxPlayers: number;
  password?: string | undefined;
  link?: boolean;
}

interface DatagramFrame {
  from: string;
  to: string | null;
  bytes: ArrayBuffer;
}

type SignalFrame = Signal & { sender: string };

export interface RoomEvents {
  onPlayers: (players: RoomPlayers) => void;
  onSignal: (peer: string, signal: Signal) => void;
  onDatagram: (peer: string, bytes: Uint8Array<ArrayBuffer>) => void;
  onStream: (peer: string, bytes: Uint8Array<ArrayBuffer>) => void;
  /** The socket came back and the room took this player in again. */
  onReturn: () => void;
  /** The same user took this seat from another tab. */
  onReplaced: () => void;
}

const ANSWER_MS = 10_000;
const REJOIN_MS = 2000;

/** This player's place in one room on the server, kept through dropped sockets. */
export class RoomClient implements Relay {
  readonly self: string;
  players: RoomPlayers = {};

  private readonly socket: NetplaySocket;
  private readonly events: RoomEvents;
  private place: {
    id: string;
    ticket: RoomTicket;
    open: OpenOptions | null;
    password?: string | undefined;
  } | null = null;
  private inRoom = false;
  /** Counts the tries to come back, so one that a later drop overtook changes nothing. */
  private rejoins = 0;
  private rejoinTimer: ReturnType<typeof setTimeout> | undefined;
  private readonly handlers: [string, Listener][];

  constructor(socket: NetplaySocket, self: string, events: RoomEvents) {
    this.socket = socket;
    this.self = self;
    this.events = events;
    this.handlers = [
      ["connect", () => this.onConnect()],
      ["disconnect", (reason: string) => this.onDisconnect(reason)],
      ["users-updated", (players: RoomPlayers) => this.onPlayers(players)],
      ["webrtc-signal", (frame: SignalFrame) => this.onSignal(frame)],
      ["input", (frame: DatagramFrame) => this.onFrame(frame, "onDatagram")],
      [
        "data-message",
        (frame: DatagramFrame) => this.onFrame(frame, "onStream"),
      ],
    ];
    for (const [event, handler] of this.handlers) socket.on(event, handler);
  }

  get ready(): boolean {
    return this.socket.connected && this.inRoom;
  }

  async open(
    id: string,
    ticket: RoomTicket,
    options: OpenOptions,
  ): Promise<void> {
    await this.request("open-room", id, ticket, options, options.password);
    this.place = { id, ticket, open: options, password: options.password };
    this.inRoom = true;
  }

  async join(id: string, ticket: RoomTicket, password?: string): Promise<void> {
    await this.request("join-room", id, ticket, null, password);
    this.place = { id, ticket, open: null, password };
    this.inRoom = true;
  }

  leave(): void {
    clearTimeout(this.rejoinTimer);
    if (this.ready) this.socket.emit("leave-room");
    this.place = null;
    this.inRoom = false;
    this.players = {};
    for (const [event, handler] of this.handlers) {
      this.socket.off(event, handler);
    }
    this.socket.disconnect();
  }

  signal(peer: string, signal: Signal): void {
    const target = this.players[peer]?.socketId;
    if (target) this.socket.emit("webrtc-signal", { target, ...signal });
  }

  datagram(bytes: Uint8Array<ArrayBuffer>, peer?: string): void {
    this.socket.emit("input", { from: this.self, to: peer ?? null, bytes });
  }

  stream(peer: string, bytes: Uint8Array<ArrayBuffer>): void {
    this.socket.emit("data-message", { from: this.self, to: peer, bytes });
  }

  private request(
    event: "open-room" | "join-room",
    id: string,
    ticket: RoomTicket,
    options: OpenOptions | null,
    password?: string,
  ): Promise<void> {
    if (!this.socket.connected) this.socket.connect();
    const extra = {
      sessionid: id,
      playerId: this.self,
      player_name: ticket.playerName,
      game_id: String(ticket.gameId),
      core: ticket.core,
      build: ticket.build,
      ...(options ? { room_name: options.roomName } : {}),
      ...(options?.link ? { link: true } : {}),
    };
    const data = {
      extra,
      ...(options ? { maxPlayers: options.maxPlayers } : {}),
      ...(password ? { password } : {}),
    };
    return new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => reject(new RoomRefused("offline")),
        ANSWER_MS,
      );
      this.socket.emit(
        event,
        data,
        (refusal?: string | null, players?: RoomPlayers) => {
          clearTimeout(timer);
          if (refusal) {
            reject(new RoomRefused(refusal));
            return;
          }
          if (players) this.onPlayers(players);
          resolve();
        },
      );
    });
  }

  private onPlayers(players: RoomPlayers): void {
    this.players = players;
    this.events.onPlayers(players);
  }

  private onSignal({ sender, ...signal }: SignalFrame): void {
    const peer = Object.keys(this.players).find(
      (id) => this.players[id]!.socketId === sender,
    );
    if (peer && peer !== this.self) this.events.onSignal(peer, signal);
  }

  private onFrame(
    frame: DatagramFrame,
    event: "onDatagram" | "onStream",
  ): void {
    // A number here would allocate that many bytes.
    if (!(frame?.bytes instanceof ArrayBuffer)) return;
    if (frame.from === this.self) return;
    if (frame.to !== null && frame.to !== this.self) return;
    if (frame.from in this.players) {
      this.events[event](frame.from, new Uint8Array(frame.bytes));
    }
  }

  private onDisconnect(reason: string): void {
    this.inRoom = false;
    // A disconnect by the server is taken to mean the user took this seat elsewhere.
    if (reason !== "io server disconnect" || !this.place) return;
    this.place = null;
    this.events.onReplaced();
  }

  private onConnect(): void {
    if (this.place && !this.inRoom) void this.rejoin();
  }

  /** Takes this player's place again after the socket dropped. */
  private async rejoin(): Promise<void> {
    clearTimeout(this.rejoinTimer);
    const { place } = this;
    if (!place || this.inRoom || !this.socket.connected) return;
    const attempt = ++this.rejoins;
    const isStale = () => this.place !== place || this.rejoins !== attempt;
    try {
      await this.request(
        "join-room",
        place.id,
        place.ticket,
        null,
        place.password,
      );
    } catch (error) {
      if (isStale()) return;
      const reason = error instanceof RoomRefused ? error.reason : null;
      // The server deletes a room that everyone dropped from, so its opener creates it again.
      if (reason === "missing" && place.open) {
        try {
          await this.request(
            "open-room",
            place.id,
            place.ticket,
            place.open,
            place.password,
          );
        } catch {
          if (!isStale()) this.retryRejoin();
          return;
        }
      } else {
        // The server may still count the dropped socket as this player for a while.
        this.retryRejoin();
        return;
      }
    }
    if (isStale()) return;
    this.inRoom = true;
    this.events.onReturn();
  }

  private retryRejoin(): void {
    this.rejoinTimer = setTimeout(() => void this.rejoin(), REJOIN_MS);
  }
}
