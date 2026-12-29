import type { Bounds, RenderedTrack, ItemKey } from "./types";
import type { Tracks } from "./useTracks";

export function buildTracks<T>(
  tracks: Tracks,
  items: readonly T[],
  getItemKey: ((item: T, index: number) => ItemKey) | undefined,
  bounds: Bounds,
): RenderedTrack<T>[] {
  const rendered: RenderedTrack<T>[] = [];
  for (let track = bounds.first; track <= bounds.last; track++) {
    const first = tracks.firstIndexOf(track);
    const cells = items
      .slice(first, tracks.firstIndexOf(track + 1))
      .map((item, offset) => {
        const index = first + offset;
        return {
          item,
          index,
          key: getItemKey ? getItemKey(item, index) : index,
        };
      });
    const [head] = cells;
    if (head) {
      rendered.push({
        key: head.key,
        startPx: tracks.trackStartPx(track),
        cells,
      });
    }
  }
  return rendered;
}
