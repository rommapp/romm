import type { Bounds, DrawnTrack, ItemKey } from "./types";
import type { Tracks } from "./useTracks";

export function buildTracks<T>(
  tracks: Tracks,
  items: readonly T[],
  getItemKey: ((item: T, index: number) => ItemKey) | undefined,
  rendered: Bounds,
): DrawnTrack<T>[] {
  const drawn: DrawnTrack<T>[] = [];
  for (let track = rendered.first; track <= rendered.last; track++) {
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
      drawn.push({
        key: head.key,
        startPx: tracks.trackStartAtPx(track),
        cells,
      });
    }
  }
  return drawn;
}
