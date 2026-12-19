import { onScopeDispose } from "vue";

export interface ScrollGlide {
  glide(to: number, ms: number): void;
  stop(): void;
}

export function useScrollGlide(
  read: () => number,
  write: (offset: number) => void,
): ScrollGlide {
  let frame: number | null = null;

  function stop(): void {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = null;
  }

  function glide(to: number, ms: number): void {
    stop();
    const from = read();
    const startedAt = performance.now();
    const tick = (now: number) => {
      const progress = Math.min(1, (now - startedAt) / ms);
      write(from + (to - from) * progress);
      frame = progress < 1 ? requestAnimationFrame(tick) : null;
    };
    frame = requestAnimationFrame(tick);
  }

  onScopeDispose(stop);
  return { glide, stop };
}
