import type { SavePactMessage } from "./savePact";

/** Bumped when the messages or the input packets change meaning. */
export const PEER_PROTOCOL = 2;

/** The cartridge a player loaded, named so others can tell whether it is theirs. */
export interface GameTag {
  romId: number;
  /** The files it was read from, for a game with several. */
  files: number[];
  hash: string;
}

/** What a player has loaded, repeated whenever it changes. */
export interface Hello {
  type: "hello";
  protocol: number;
  core: string;
  build: string;
  game: GameTag | null;
  ready: boolean;
  /** Set while a game runs, so a newcomer knows to take the empty seat. */
  playing: boolean;
}

/**
 * Starts everyone on the same machine at once, from saves or from a running state.
 * With a state, the body is packed whole.
 */
export interface Launch {
  type: "launch";
  generation: number;
  /** The player in each seat, null for one left empty. */
  seats: (string | null)[];
  options: Record<string, string>;
  /** Unix time the cartridges' clocks start from. */
  clock: number;
  maxRollback: number;
  /** Bytes of machine state at the front of the body, or none to boot afresh. */
  stateSize: number | null;
  /** Bytes of each cartridge's save after it, null for none. */
  saveSizes: (number | null)[];
}

export type PeerMessage =
  | Hello
  | Launch
  /** The sender's own battery save, for a link room. */
  | { type: "save"; present: boolean }
  /** The sender stands at the launch's first frame, on a machine with this hash. */
  | { type: "launched"; generation: number; hash: number }
  | { type: "failed"; generation: number }
  | { type: "resync"; generation: number }
  | { type: "pause"; paused: boolean }
  | { type: "bye" }
  | SavePactMessage;

const LENGTH_BYTES = 4;

/** A JSON head, then raw bytes. */
export function encodeMessage(
  message: PeerMessage,
  body: Uint8Array = new Uint8Array(0),
): Uint8Array<ArrayBuffer> {
  const head = new TextEncoder().encode(JSON.stringify(message));
  const bytes = new Uint8Array(LENGTH_BYTES + head.length + body.length);
  new DataView(bytes.buffer).setUint32(0, head.length);
  bytes.set(head, LENGTH_BYTES);
  bytes.set(body, LENGTH_BYTES + head.length);
  return bytes;
}

/** The message in `bytes`, or null when a peer sent something malformed. */
export function decodeMessage(
  bytes: Uint8Array<ArrayBuffer>,
): { message: PeerMessage; body: Uint8Array<ArrayBuffer> } | null {
  if (bytes.length < LENGTH_BYTES) return null;
  const size = new DataView(bytes.buffer, bytes.byteOffset).getUint32(0);
  const end = LENGTH_BYTES + size;
  if (end > bytes.length) return null;
  try {
    const head: unknown = JSON.parse(
      new TextDecoder().decode(bytes.subarray(LENGTH_BYTES, end)),
    );
    if (typeof head !== "object" || head === null || !("type" in head)) {
      return null;
    }
    return { message: head as PeerMessage, body: bytes.subarray(end) };
  } catch {
    return null;
  }
}
