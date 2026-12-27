const DATA = 0;
const ACK = 1;
const HEADER = 6;
/** The server drops relayed payloads over 4096 bytes. */
export const CHUNK_BYTES = 3 * 1024;
/** Chunks sent ahead of their acknowledgement, which paces a big state. */
const WINDOW = 128;
const RESEND_MS = 1500;
/** Well above any packed state, so a peer cannot fill this tab's memory. */
const MAX_MESSAGE_BYTES = 64 * 1024 * 1024;

export interface ReliableOptions {
  send: (frame: Uint8Array<ArrayBuffer>) => void;
  onMessage: (message: Uint8Array<ArrayBuffer>) => void;
  now?: () => number;
}

function frame(kind: number, sequence: number, last: boolean, size = 0) {
  const bytes = new Uint8Array(HEADER + size);
  const view = new DataView(bytes.buffer);
  view.setUint8(0, kind);
  view.setUint8(1, last ? 1 : 0);
  view.setUint32(2, sequence);
  return bytes;
}

/**
 * Whole messages in order over any path, even one that changes halfway.
 *
 * A data channel and the server's relay each lose what they held when they
 * drop, so this counts chunks itself and repeats what was never acknowledged.
 */
export class ReliableStream {
  private readonly options: ReliableOptions;
  private readonly now: () => number;
  /** Sent or waiting chunks, the first being `base`. */
  private readonly queue: { last: boolean; bytes: Uint8Array }[] = [];
  private base = 0;
  private next = 0;
  private movedAt = 0;
  private expected = 0;
  private parts: Uint8Array[] = [];
  private received = 0;

  constructor(options: ReliableOptions) {
    this.options = options;
    this.now = options.now ?? (() => performance.now());
  }

  post(message: Uint8Array): void {
    if (!this.queue.length) this.movedAt = this.now();
    let at = 0;
    do {
      const bytes = message.subarray(at, at + CHUNK_BYTES);
      at += CHUNK_BYTES;
      this.queue.push({ last: at >= message.length, bytes });
    } while (at < message.length);
    this.fill();
  }

  receive(bytes: Uint8Array): void {
    if (bytes.length < HEADER) return;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const sequence = view.getUint32(2);
    if (view.getUint8(0) === ACK) {
      const passed = sequence - this.base;
      if (passed <= 0 || passed > this.queue.length) return;
      this.queue.splice(0, passed);
      this.base = sequence;
      this.next = Math.max(this.next, sequence);
      this.movedAt = this.now();
      this.fill();
      return;
    }
    if (sequence === this.expected) {
      this.expected++;
      this.received += bytes.length - HEADER;
      if (this.received <= MAX_MESSAGE_BYTES) {
        this.parts.push(bytes.slice(HEADER));
      } else this.parts = [];
      if (view.getUint8(1)) this.finish();
    }
    this.options.send(frame(ACK, this.expected, false));
  }

  /** Repeats what went unanswered; call it a few times a second. */
  tick(): void {
    if (!this.queue.length || this.now() - this.movedAt < RESEND_MS) return;
    this.resend();
  }

  /** Repeats everything unacknowledged at once, for a path that just changed. */
  resend(): void {
    this.next = this.base;
    this.movedAt = this.now();
    this.fill();
  }

  private fill(): void {
    const end = this.base + Math.min(this.queue.length, WINDOW);
    for (; this.next < end; this.next++) {
      const { last, bytes } = this.queue[this.next - this.base]!;
      const out = frame(DATA, this.next, last, bytes.length);
      out.set(bytes, HEADER);
      this.options.send(out);
    }
  }

  private finish(): void {
    const { received } = this;
    this.received = 0;
    if (received > MAX_MESSAGE_BYTES) return;
    const size = this.parts.reduce((sum, part) => sum + part.length, 0);
    const message = new Uint8Array(size);
    let at = 0;
    for (const part of this.parts) {
      message.set(part, at);
      at += part.length;
    }
    this.parts = [];
    this.options.onMessage(message);
  }
}
