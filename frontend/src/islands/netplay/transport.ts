import { ReliableStream } from "./reliable";

/** What signalling carries; the server passes it on without reading it. */
export interface Signal {
  offer?: { sdp: string; attempt: number } | null;
  answer?: { sdp: string; attempt: number } | null;
  candidate?: { init: RTCIceCandidateInit; attempt: number } | null;
  requestRenegotiate?: boolean;
}

/** The path through the server, used whenever there is no direct one. */
export interface Relay {
  readonly ready: boolean;
  signal(peer: string, signal: Signal): void;
  /** Sends to one peer, or to everyone in the room; may be lost. */
  datagram(bytes: Uint8Array<ArrayBuffer>, peer?: string): void;
  stream(peer: string, bytes: Uint8Array<ArrayBuffer>): void;
}

/** How a peer is reached: directly, through the server, or not at all. */
export type Path = "direct" | "relay" | "silent";

const PING = 0;
const PONG = 1;
const INPUT = 2;

const TICK_MS = 250;
/** How long the direct path can be silent before inputs also take the relay. */
const DIRECT_STALE_MS = 700;
const SILENT_MS = 3000;
/** How long one attempt at a direct path may take before the next. */
const ATTEMPT_MS = 12_000;
const MAX_ATTEMPT_MS = 60_000;
/** Candidates kept for a description that is still to come. */
const MAX_EARLY = 64;
/** How long a direct path may stutter before it is set up afresh. */
const RETRY_MS = 3000;
const RTT_SMOOTHING = 0.2;

export interface LinkOptions {
  self: string;
  peer: string;
  relay: Relay;
  createConnection: () => RTCPeerConnection | null;
  onInput: (bytes: Uint8Array<ArrayBuffer>) => void;
  onMessage: (bytes: Uint8Array<ArrayBuffer>) => void;
  onPath: (path: Path) => void;
  now?: () => number;
}

/** A line to one other player, over whichever path works right now. */
export class PeerLink {
  path: Path = "silent";
  /** Round trip in milliseconds, or null before the first answer. */
  rtt: number | null = null;

  private readonly options: LinkOptions;
  private readonly now: () => number;
  private readonly offers: boolean;
  private readonly stream: ReliableStream;
  private connection: RTCPeerConnection | null = null;
  private inputs: RTCDataChannel | null = null;
  private messages: RTCDataChannel | null = null;
  private attempt = 0;
  /** Used to space out the next attempt. */
  private attemptsSinceDirect = 0;
  private retryAt = 0;
  /** Candidates that arrived ahead of the description they belong to. */
  private early: { init: RTCIceCandidateInit; attempt: number }[] = [];
  private heardAt = -Infinity;
  private directAt = -Infinity;
  private closed = false;

  constructor(options: LinkOptions) {
    this.options = options;
    this.now = options.now ?? (() => performance.now());
    // Exactly one side offers, so two offers never cross.
    this.offers = options.self < options.peer;
    this.stream = new ReliableStream({
      now: this.now,
      onMessage: options.onMessage,
      send: (bytes) => {
        if (this.isDirect() && this.messages?.readyState === "open") {
          this.messages.send(bytes);
        } else if (options.relay.ready) {
          options.relay.stream(options.peer, bytes);
        }
      },
    });
  }

  /** Whether the direct path was heard from just now. */
  isDirect(): boolean {
    return (
      this.inputs?.readyState === "open" &&
      this.now() - this.directAt < DIRECT_STALE_MS
    );
  }

  /** Sends on the direct path, even one that seems stale, in case it is back. */
  sendDirect(bytes: Uint8Array<ArrayBuffer>): void {
    if (this.inputs?.readyState === "open") this.inputs.send(bytes);
  }

  post(message: Uint8Array): void {
    this.stream.post(message);
  }

  /** Takes a packet from this peer, which came over the relay unless `direct`. */
  receiveDatagram(bytes: Uint8Array<ArrayBuffer>, direct = false): void {
    const now = this.now();
    this.heardAt = now;
    if (direct) this.directAt = now;
    const body = bytes.subarray(1);
    switch (bytes[0]) {
      case PING: {
        const pong = bytes.slice();
        pong[0] = PONG;
        this.answer(pong, direct);
        break;
      }
      case PONG: {
        const sent = new DataView(body.buffer, body.byteOffset).getFloat64(0);
        const rtt = now - sent;
        this.rtt =
          this.rtt === null ? rtt : this.rtt + (rtt - this.rtt) * RTT_SMOOTHING;
        break;
      }
      case INPUT:
        this.options.onInput(body);
        break;
    }
    this.updatePath();
  }

  /** Takes bytes of this peer's message stream, over the relay unless `direct`. */
  receiveStream(bytes: Uint8Array, direct = false): void {
    this.heardAt = this.now();
    // A big state delays the pings behind it, so its own bytes also count as a sign of life.
    if (direct) this.directAt = this.heardAt;
    this.stream.receive(bytes);
    this.updatePath();
  }

  async receiveSignal(signal: Signal): Promise<void> {
    try {
      if (signal.requestRenegotiate) {
        if (this.offers) this.dropConnection();
      } else if (signal.offer && !this.offers) {
        await this.answerOffer(signal.offer);
      } else if (signal.answer && this.offers) {
        if (signal.answer.attempt !== this.attempt || !this.connection) return;
        await this.connection.setRemoteDescription({
          type: "answer",
          sdp: signal.answer.sdp,
        });
        await this.addEarly();
      } else if (signal.candidate) {
        if (this.early.length >= MAX_EARLY) return;
        this.early.push(signal.candidate);
        await this.addEarly();
      }
    } catch (error) {
      // The relay carries the game meanwhile, and the next attempt starts clean.
      console.error("Direct netplay connection attempt failed", error);
      this.dropConnection();
    }
  }

  tick(): void {
    if (this.closed) return;
    const now = this.now();
    const ping = new Uint8Array(9);
    ping[0] = PING;
    new DataView(ping.buffer).setFloat64(1, now);
    this.sendDirect(ping);
    if (!this.isDirect() && this.options.relay.ready) {
      this.options.relay.datagram(ping, this.options.peer);
    }
    this.stream.tick();
    if (this.isDirect()) {
      this.attemptsSinceDirect = 0;
      this.retryAt = now + RETRY_MS;
    } else if (this.offers && now >= this.retryAt && this.options.relay.ready) {
      this.offer().catch((error: unknown) => {
        console.error("Offering a direct netplay connection failed", error);
        this.dropConnection();
      });
    }
    this.updatePath();
  }

  /** Repeats unanswered messages and looks for a direct path again. */
  refresh(): void {
    this.stream.resend();
    this.attemptsSinceDirect = 0;
    this.retryAt = 0;
  }

  close(): void {
    this.closed = true;
    this.dropConnection();
  }

  private answer(pong: Uint8Array<ArrayBuffer>, direct: boolean): void {
    if (direct) this.sendDirect(pong);
    else if (this.options.relay.ready) {
      this.options.relay.datagram(pong, this.options.peer);
    }
  }

  private updatePath(): void {
    const path =
      this.now() - this.heardAt > SILENT_MS
        ? "silent"
        : this.isDirect()
          ? "direct"
          : "relay";
    if (path === this.path || this.closed) return;
    const before = this.path;
    this.path = path;
    if (before === "direct") this.stream.resend();
    this.options.onPath(path);
  }

  private async offer(): Promise<void> {
    this.dropConnection();
    this.attemptsSinceDirect++;
    this.retryAt =
      this.now() +
      Math.min(ATTEMPT_MS * this.attemptsSinceDirect, MAX_ATTEMPT_MS);
    const connection = this.connect(++this.attempt);
    if (!connection) return;
    const { attempt } = this;
    const description = await connection.createOffer();
    await connection.setLocalDescription(description);
    if (this.connection !== connection) return;
    this.options.relay.signal(this.options.peer, {
      offer: { sdp: description.sdp ?? "", attempt },
    });
  }

  private async answerOffer({
    sdp,
    attempt,
  }: {
    sdp: string;
    attempt: number;
  }): Promise<void> {
    this.dropConnection();
    this.attempt = attempt;
    const connection = this.connect(attempt);
    if (!connection) return;
    await connection.setRemoteDescription({ type: "offer", sdp });
    await this.addEarly();
    const description = await connection.createAnswer();
    await connection.setLocalDescription(description);
    if (this.connection !== connection) return;
    this.options.relay.signal(this.options.peer, {
      answer: { sdp: description.sdp ?? "", attempt },
    });
  }

  private connect(attempt: number): RTCPeerConnection | null {
    const connection = this.options.createConnection();
    if (!connection) return null;
    this.connection = connection;
    connection.onicecandidate = ({ candidate }) => {
      if (!candidate || this.connection !== connection) return;
      this.options.relay.signal(this.options.peer, {
        candidate: { init: candidate.toJSON(), attempt },
      });
    };
    connection.onconnectionstatechange = () => {
      if (this.connection !== connection) return;
      if (connection.connectionState === "failed") this.lostDirect();
    };
    this.inputs = connection.createDataChannel("inputs", {
      negotiated: true,
      id: 0,
      ordered: false,
      maxRetransmits: 0,
    });
    this.messages = connection.createDataChannel("messages", {
      negotiated: true,
      id: 1,
    });
    for (const channel of [this.inputs, this.messages]) {
      channel.binaryType = "arraybuffer";
      channel.onclose = () => {
        if (this.connection === connection) this.lostDirect();
      };
    }
    this.inputs.onmessage = ({ data }: MessageEvent<ArrayBuffer>) =>
      this.receiveDatagram(new Uint8Array(data), true);
    this.messages.onmessage = ({ data }: MessageEvent<ArrayBuffer>) =>
      this.receiveStream(new Uint8Array(data), true);
    return connection;
  }

  private lostDirect(): void {
    this.dropConnection();
    if (!this.offers && this.options.relay.ready) {
      this.options.relay.signal(this.options.peer, {
        requestRenegotiate: true,
      });
    }
  }

  private dropConnection(): void {
    const { connection } = this;
    this.connection = null;
    this.inputs = null;
    this.messages = null;
    this.directAt = -Infinity;
    this.retryAt = this.now() + RETRY_MS;
    connection?.close();
    this.updatePath();
  }

  private async addEarly(): Promise<void> {
    if (!this.connection?.remoteDescription) return;
    const ready = this.early.filter(({ attempt }) => attempt === this.attempt);
    this.early = this.early.filter(({ attempt }) => attempt > this.attempt);
    for (const { init } of ready) await this.connection.addIceCandidate(init);
  }
}

export interface MeshOptions {
  self: string;
  relay: Relay;
  createConnection: () => RTCPeerConnection | null;
  onInput: (peer: string, bytes: Uint8Array<ArrayBuffer>) => void;
  onMessage: (peer: string, bytes: Uint8Array<ArrayBuffer>) => void;
  onPath: (peer: string, path: Path) => void;
  now?: () => number;
}

/** A line to every other player in the room. No player forwards another's bytes. */
export class Mesh {
  readonly links = new Map<string, PeerLink>();
  private readonly options: MeshOptions;
  private readonly timer: ReturnType<typeof setInterval>;

  constructor(options: MeshOptions) {
    this.options = options;
    this.timer = setInterval(() => {
      for (const link of this.links.values()) link.tick();
    }, TICK_MS);
  }

  add(peer: string): PeerLink {
    const known = this.links.get(peer);
    if (known) return known;
    const { options } = this;
    const link = new PeerLink({
      self: options.self,
      peer,
      relay: options.relay,
      createConnection: options.createConnection,
      onInput: (bytes) => options.onInput(peer, bytes),
      onMessage: (bytes) => options.onMessage(peer, bytes),
      onPath: (path) => options.onPath(peer, path),
      ...(options.now ? { now: options.now } : {}),
    });
    this.links.set(peer, link);
    link.tick();
    return link;
  }

  remove(peer: string): void {
    this.links.get(peer)?.close();
    this.links.delete(peer);
  }

  /** Sends an input packet to everyone, and over the relay too if a direct path is down. */
  sendInput(packet: Uint8Array): void {
    const bytes = new Uint8Array(packet.length + 1);
    bytes[0] = INPUT;
    bytes.set(packet, 1);
    let relayed = false;
    for (const link of this.links.values()) {
      link.sendDirect(bytes);
      // A silent peer is pinged, and gets the inputs again once it answers.
      relayed ||= link.path !== "silent" && !link.isDirect();
    }
    if (relayed && this.options.relay.ready) this.options.relay.datagram(bytes);
  }

  post(peer: string, message: Uint8Array): void {
    this.links.get(peer)?.post(message);
  }

  refresh(): void {
    for (const link of this.links.values()) link.refresh();
  }

  close(): void {
    clearInterval(this.timer);
    for (const link of this.links.values()) link.close();
    this.links.clear();
  }
}
