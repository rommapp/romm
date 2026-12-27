/** Often enough that a game of 60 frames a second never waits a whole one. */
const HIDDEN_TICK_MS = 8;

/**
 * Calls `tick` at every display refresh, and from a worker while the tab is hidden.
 *
 * A hidden tab gets no refreshes and slow timers, which would stop the game for
 * everyone else in the room. A worker's timer keeps its pace.
 *
 * Returns:
 *   A function that stops it.
 */
export function startTicker(tick: (now: number) => void): () => void {
  let frame = 0;
  const refresh = () => {
    tick(performance.now());
    frame = requestAnimationFrame(refresh);
  };
  frame = requestAnimationFrame(refresh);

  const source = `setInterval(() => postMessage(0), ${HIDDEN_TICK_MS})`;
  let worker: Worker | null = null;
  const stopWorker = () => {
    worker?.terminate();
    worker = null;
  };
  const onVisibility = () => {
    stopWorker();
    if (!document.hidden) return;
    const url = URL.createObjectURL(
      new Blob([source], { type: "text/javascript" }),
    );
    worker = new Worker(url);
    URL.revokeObjectURL(url);
    worker.onmessage = () => tick(performance.now());
  };
  document.addEventListener("visibilitychange", onVisibility);
  onVisibility();

  return () => {
    cancelAnimationFrame(frame);
    stopWorker();
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
