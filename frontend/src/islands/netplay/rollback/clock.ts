/** How many frames the clock can fall behind before it gives up and starts afresh. */
const MAX_CATCH_UP = 4;
/** The most a side slows down or speeds up to meet its peers. */
const MAX_DRIFT = 0.03;
const DRIFT_PER_FRAME = 0.01;
/** Peers that are level still measure a little under a frame apart, since packets take time to arrive. */
const LEVEL = 1;

/** Turns display refreshes into game frames, bending its rate to meet the peers. */
export class FrameClock {
  private readonly fps: number;
  private due: number | null = null;

  constructor(fps: number) {
    this.fps = fps;
  }

  /**
   * How many frames to run now.
   *
   * Args:
   *   now: the time in milliseconds.
   *   skew: how many frames this side is ahead of its peers.
   */
  frames(now: number, skew = 0): number {
    const drift =
      Math.abs(skew) < LEVEL
        ? 0
        : Math.max(-MAX_DRIFT, Math.min(MAX_DRIFT, skew * DRIFT_PER_FRAME));
    const period = (1000 / this.fps) * (1 + drift);
    if (this.due === null || now - this.due > period * MAX_CATCH_UP) {
      this.due = now;
    }
    let count = 0;
    while (this.due <= now) {
      this.due += period;
      count++;
    }
    return count;
  }
}
