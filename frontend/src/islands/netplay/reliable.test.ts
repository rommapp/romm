import { describe, expect, it } from "vitest";
import { CHUNK_BYTES, ReliableStream } from "./reliable";

function pair(lose: (frame: number) => boolean = () => false) {
  let now = 0;
  let sent = 0;
  const wire: (() => void)[] = [];
  const got: Uint8Array[][] = [[], []];
  const streams: ReliableStream[] = [0, 1].map(
    (side) =>
      new ReliableStream({
        now: () => now,
        onMessage: (message) => got[side]!.push(message),
        send: (bytes) => {
          if (!lose(sent++)) wire.push(() => streams[1 - side]!.receive(bytes));
        },
      }),
  );
  const run = (rounds = 1) => {
    for (let i = 0; i < rounds; i++) {
      while (wire.length) wire.shift()!();
      now += 2000;
      streams.forEach((stream) => stream.tick());
    }
  };
  return { streams, got, run, sent: () => sent };
}

const big = (size: number) =>
  Uint8Array.from({ length: size }, (_, i) => i * 7);

describe("ReliableStream", () => {
  it("delivers messages whole and in order, empty ones too", () => {
    const { streams, got, run } = pair();
    const messages = [
      big(3),
      big(CHUNK_BYTES * 3 + 5),
      big(0),
      big(CHUNK_BYTES),
    ];
    messages.forEach((message) => streams[0]!.post(message));
    run();
    expect(got[1]).toEqual(messages);
    expect(got[0]).toEqual([]);
  });

  it("throws away a message past the limit and reads the next", () => {
    const got: Uint8Array[] = [];
    const stream = new ReliableStream({
      send: () => {},
      onMessage: (message) => got.push(message),
    });
    const chunk = (sequence: number, last: boolean, size: number) => {
      const bytes = new Uint8Array(6 + size);
      bytes[1] = last ? 1 : 0;
      new DataView(bytes.buffer).setUint32(2, sequence);
      return bytes;
    };
    stream.receive(chunk(0, false, 40 * 1024 * 1024));
    stream.receive(chunk(1, true, 40 * 1024 * 1024));
    stream.receive(chunk(2, true, 3));
    expect(got).toEqual([new Uint8Array(3)]);
  });

  it("paces a message larger than its window", () => {
    const { streams, got, run, sent } = pair();
    const message = big(CHUNK_BYTES * 400);
    streams[0]!.post(message);
    expect(sent()).toBe(128);
    run();
    expect(got[1]).toEqual([message]);
  });

  it("repeats what a dropped path swallowed, once each at the far end", () => {
    // One frame in three goes missing, answers included.
    const { streams, got, run } = pair((frame) => frame % 3 === 1);
    const messages = [big(CHUNK_BYTES * 4), big(9), big(70)];
    messages.forEach((message) => streams[0]!.post(message));
    streams[1]!.post(big(5));
    run(40);
    expect(got[1]).toEqual(messages);
    expect(got[0]).toEqual([big(5)]);
  });
});
