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
  trackStartAtPx: (track: number) => number;
  trackEndAtPx: (track: number) => number;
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

  /** Start of track `i`, with the transient shift folded in. The shift never
   *  reorders the table: it only ever pulls the rows below a growing item back
   *  towards it, by less than that item has already grown. */
  function trackStartAtPx(track: number): number {
    const shift = options.offsetShift();
    const startPx = trackStartsPx.value[track] ?? 0;
    return startPx + (shift && track > shift.fromIndex ? shift.px : 0);
  }

  const trackEndAtPx = (track: number) => trackStartAtPx(track + 1);

  const totalSizePx = computed(() => trackStartAtPx(trackCount.value));

  return {
    trackCount,
    totalSizePx,
    trackOf,
    firstIndexOf,
    trackStartAtPx,
    trackEndAtPx,
  };
}
