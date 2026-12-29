import { type ComputedRef, computed } from "vue";
import type { OffsetShift } from "./types";

export interface TracksOptions<T> {
  items: () => readonly T[];
  getItemThicknessPx: (item: T, index: number) => number;
  offsetShift: () => OffsetShift | undefined;
}

export interface Tracks {
  trackCount: ComputedRef<number>;
  totalSizePx: ComputedRef<number>;
  trackOf: (index: number) => number;
  firstIndexOf: (track: number) => number;
  trackStartPx: (track: number) => number;
  trackEndPx: (track: number) => number;
}

export function useTracks<T>(options: TracksOptions<T>): Tracks {
  const trackCount = computed(() => options.items().length);

  const trackOf = (index: number) => index;
  const firstIndexOf = (track: number) => Math.min(trackCount.value, track);

  // trackStartsPx[i] = start of track i. trackStartsPx[N] = totalSizePx.
  // Size N+1 so we can answer "end of track i" as trackStartsPx[i+1].
  const trackStartsPx = computed<number[]>(() => {
    const startsPx = [0];
    let endPx = 0;
    options.items().forEach((item, i) => {
      const thicknessPx = options.getItemThicknessPx(item, i);
      endPx +=
        Number.isFinite(thicknessPx) && thicknessPx > 0 ? thicknessPx : 0;
      startsPx.push(endPx);
    });
    return startsPx;
  });

  // The shift pulls later tracks back by less than the growing item has grown,
  // so starts stay in ascending order for the binary searches.
  function trackStartPx(track: number): number {
    const shift = options.offsetShift();
    const startPx = trackStartsPx.value[track] ?? 0;
    return startPx + (shift && track > shift.fromIndex ? shift.px : 0);
  }

  const trackEndPx = (track: number) => trackStartPx(track + 1);

  const totalSizePx = computed(() => trackStartPx(trackCount.value));

  return {
    trackCount,
    totalSizePx,
    trackOf,
    firstIndexOf,
    trackStartPx,
    trackEndPx,
  };
}
