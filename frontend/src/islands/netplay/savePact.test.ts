import { describe, expect, it, vi } from "vitest";
import { SavePact, type SavePactMessage } from "./savePact";

const saves = (...values: number[]) => values.map((v) => Uint8Array.of(v));

function side() {
  const sent: SavePactMessage[] = [];
  const store = vi.fn();
  const pact = new SavePact({ send: (m) => sent.push(m), store });
  pact.begin(saves(0, 0));
  return { pact, sent, store };
}

/** Offers the same saves at `count` checks in a row. */
function hold(pact: SavePact, from: number, count: number, held = saves(1, 2)) {
  for (let i = 0; i < count; i++) pact.offer(4, from + i * 60, held);
}

describe("SavePact", () => {
  it("waits for a save to sit still before offering it", () => {
    const { pact, sent } = side();
    pact.offer(4, 60, saves(1, 0));
    pact.offer(4, 120, saves(1, 1));
    pact.offer(4, 180, saves(1, 2));
    pact.offer(4, 240, saves(1, 2));
    expect(sent).toEqual([]);
    pact.offer(4, 300, saves(1, 2));
    expect(sent).toHaveLength(1);
  });

  it("stores a pair only once the other side read the same one", () => {
    const a = side();
    const b = side();
    hold(a.pact, 60, 3);
    hold(b.pact, 60, 3);
    expect(a.store).not.toHaveBeenCalled();
    b.sent.forEach((m) => a.pact.receive(m));
    a.sent.forEach((m) => b.pact.receive(m));
    expect(a.store).toHaveBeenCalledExactlyOnceWith(saves(1, 2));
    expect(b.store).toHaveBeenCalledExactlyOnceWith(saves(1, 2));
    expect(a.pact.pending).toBe(false);
  });

  it("refuses a pair the other side read differently, or at another frame", () => {
    const { pact, sent, store } = side();
    hold(pact, 60, 3);
    const offer = sent[0]!;
    pact.receive({ ...offer, hash: "other" });
    pact.receive({ ...offer, frame: offer.frame + 60 });
    pact.receive({ ...offer, generation: 5 });
    expect(store).not.toHaveBeenCalled();
    expect(pact.pending).toBe(true);
  });

  it("offers nothing when a change was undone", () => {
    const { pact, sent } = side();
    pact.offer(4, 60, saves(5, 5));
    hold(pact, 120, 5, saves(0, 0));
    expect(sent).toEqual([]);
    expect(pact.pending).toBe(false);
  });
});
