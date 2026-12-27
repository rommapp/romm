import { bytesEqual, saveContentHash } from "@/utils/saveSync/hash";

/** One side's word on what both saves held at a settled frame. */
export interface SavePactMessage {
  type: "saves";
  generation: number;
  frame: number;
  hash: string;
}

/** The battery save of each seat, null for a cartridge without one. */
export type Saves = (Uint8Array<ArrayBuffer> | null)[];

/** Checks a save must sit unchanged through, so one still being written is not kept. */
const STILL_CHECKS = 2;
/** Offers kept for an answer; at one a second, far more than a line can owe. */
const MAX_OFFERS = 30;

/**
 * Keeps two linked games' saves from the same moment on both sides.
 *
 * Both sides run both machines, so each reads both saves at the same settled
 * frames. A pair is stored only once the other side read exactly the same one,
 * which is what keeps a trade from being saved by one player alone.
 */
export class SavePact {
  private readonly send: (message: SavePactMessage) => void;
  private readonly store: (saves: Saves) => void;
  private readonly offers = new Map<string, { hash: string; saves: Saves }>();
  private readonly answers = new Map<string, string>();
  private last: Saves | null = null;
  private still = 0;
  private stored: string | null = null;
  /** Whether a change is waiting for both sides to agree on it. */
  pending = false;

  constructor(options: {
    send: (message: SavePactMessage) => void;
    store: (saves: Saves) => void;
  }) {
    this.send = options.send;
    this.store = options.store;
  }

  /** Starts from saves both sides already hold. */
  begin(saves: Saves): void {
    this.stored = hashOf(saves);
    this.last = saves;
    this.still = 0;
    this.pending = false;
    this.offers.clear();
    this.answers.clear();
  }

  /** Takes both saves as they stood at a settled frame. */
  offer(generation: number, frame: number, saves: Saves): void {
    const same = this.last?.every((save, i) => bytesEqual(save, saves[i]!));
    this.last = saves;
    this.still = same ? this.still + 1 : 0;
    if (!same) this.pending = true;
    if (!this.pending || this.still < STILL_CHECKS) return;
    const hash = hashOf(saves);
    if (hash === this.stored) {
      this.pending = false;
      return;
    }
    const key = `${generation}:${frame}`;
    this.offers.set(key, { hash, saves });
    trim(this.offers);
    this.send({ type: "saves", generation, frame, hash });
    this.settle(key);
  }

  receive({ generation, frame, hash }: SavePactMessage): void {
    const key = `${generation}:${frame}`;
    this.answers.set(key, hash);
    trim(this.answers);
    this.settle(key);
  }

  private settle(key: string): void {
    const offer = this.offers.get(key);
    if (!offer || this.answers.get(key) !== offer.hash) return;
    this.offers.delete(key);
    this.answers.delete(key);
    if (offer.hash === this.stored) return;
    this.stored = offer.hash;
    if (this.last && hashOf(this.last) === offer.hash) this.pending = false;
    this.store(offer.saves);
  }
}

function hashOf(saves: Saves): string {
  return saves.map((save) => (save ? saveContentHash(save) : "")).join(":");
}

function trim(map: Map<string, unknown>): void {
  for (const key of map.keys()) {
    if (map.size <= MAX_OFFERS) return;
    map.delete(key);
  }
}
