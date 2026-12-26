/** One player's controller during one frame. */
export interface PadInput {
  /** Libretro joypad bits, bit 0 being B. */
  buttons: number;
  /** Left X, left Y, right X, right Y as four signed bytes, low byte first. */
  sticks: number;
}

export const NEUTRAL: PadInput = { buttons: 0, sticks: 0 };

export function sameInput(a: PadInput, b: PadInput): boolean {
  return a.buttons === b.buttons && a.sticks === b.sticks;
}

export interface InputPacket {
  player: number;
  /** The sender's next frame to run, which drives time sync. */
  frame: number;
  /** The first frame the sender still needs, per player. */
  needs: number[];
  /** The frame of `inputs[0]`; the rest follow it one by one. */
  start: number;
  inputs: PadInput[];
  /** A settled frame and the hash of the state it started from. */
  check: { frame: number; hash: number } | null;
}

const INPUT_BYTES = 6;
const NO_CHECK = 0xffffffff;
export const MAX_PACKET_INPUTS = 64;

/** Packs an input packet; every one repeats all unacknowledged frames, so loss needs no resend. */
export function encodePacket(packet: InputPacket): Uint8Array<ArrayBuffer> {
  const header = 1 + 4 + 1 + packet.needs.length * 4 + 8 + 4 + 1;
  const bytes = new Uint8Array(header + packet.inputs.length * INPUT_BYTES);
  const view = new DataView(bytes.buffer);
  let at = 0;
  view.setUint8(at, packet.player);
  view.setUint32((at += 1), packet.frame);
  view.setUint8((at += 4), packet.needs.length);
  at += 1;
  for (const frame of packet.needs) {
    view.setUint32(at, frame);
    at += 4;
  }
  view.setUint32(at, packet.check?.frame ?? NO_CHECK);
  view.setUint32((at += 4), packet.check?.hash ?? 0);
  view.setUint32((at += 4), packet.start);
  view.setUint8((at += 4), packet.inputs.length);
  at += 1;
  for (const input of packet.inputs) {
    view.setUint16(at, input.buttons);
    view.setUint32(at + 2, input.sticks);
    at += INPUT_BYTES;
  }
  return bytes;
}

/** The packet in `bytes`, or null when a peer sent something malformed. */
export function decodePacket(
  bytes: Uint8Array,
  players: number,
): InputPacket | null {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  try {
    let at = 0;
    const player = view.getUint8(at);
    const frame = view.getUint32((at += 1));
    const count = view.getUint8((at += 4));
    at += 1;
    if (player >= players || count !== players) return null;
    const needs: number[] = [];
    for (let i = 0; i < count; i++, at += 4) needs.push(view.getUint32(at));
    const checkFrame = view.getUint32(at);
    const hash = view.getUint32((at += 4));
    const start = view.getUint32((at += 4));
    const length = view.getUint8((at += 4));
    at += 1;
    if (length > MAX_PACKET_INPUTS) return null;
    const inputs: PadInput[] = [];
    for (let i = 0; i < length; i++, at += INPUT_BYTES) {
      inputs.push({
        buttons: view.getUint16(at),
        sticks: view.getUint32(at + 2),
      });
    }
    const check = checkFrame === NO_CHECK ? null : { frame: checkFrame, hash };
    return { player, frame, needs, start, inputs, check };
  } catch (error) {
    if (error instanceof RangeError) return null;
    throw error;
  }
}
