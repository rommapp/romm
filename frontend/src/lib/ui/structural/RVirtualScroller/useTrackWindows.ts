import { type Ref, computed } from "vue";
import { type Bounds, EMPTY_BOUNDS } from "./types";
import type { Tracks } from "./useTracks";

export interface TrackWindowsOptions {
  tracks: Tracks;
  scrollStartPx: Readonly<Ref<number>>;
  containerSizePx: Readonly<Ref<number>>;
  listStartPx: Readonly<Ref<number>>;
  startInsetPx: () => number;
  endInsetPx: () => number;
  overscanTracks: () => number;
}

export function binarySearchFirstTrackIndex(
  trackCount: number,
  trackEndPx: (track: number) => number,
  startPx: number,
): number {
  let lo = 0;
  let hi = trackCount - 1;
  if (hi < 0) return 0;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (trackEndPx(mid) > startPx) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

export function binarySearchLastTrackIndex(
  trackCount: number,
  trackStartPx: (track: number) => number,
  endPx: number,
): number {
  let lo = 0;
  let hi = trackCount - 1;
  if (hi < 0) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1; // bias up to terminate
    if (trackStartPx(mid) < endPx) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

export function useTrackWindows(options: TrackWindowsOptions) {
  const { tracks } = options;

  function boundsWithin(startPx: number, sizePx: number): Bounds {
    // The list is empty, the band has no size, or the list lies outside it.
    if (
      tracks.trackCount.value === 0 ||
      sizePx <= 0 ||
      startPx + sizePx <= 0 ||
      startPx >= tracks.totalSizePx.value
    ) {
      return EMPTY_BOUNDS;
    }
    const first = binarySearchFirstTrackIndex(
      tracks.trackCount.value,
      tracks.trackEndPx,
      Math.max(0, startPx),
    );
    const last = binarySearchLastTrackIndex(
      tracks.trackCount.value,
      tracks.trackStartPx,
      startPx + sizePx,
    );
    if (first > last) return EMPTY_BOUNDS;
    return { first, last };
  }

  function itemsOf(bounds: Bounds): Bounds {
    if (bounds.last < bounds.first) return EMPTY_BOUNDS;
    return {
      first: tracks.firstIndexOf(bounds.first),
      last: tracks.firstIndexOf(bounds.last + 1) - 1,
    };
  }

  // The viewport start relative to the list's start edge.
  const viewStartPx = computed(
    () => options.scrollStartPx.value - options.listStartPx.value,
  );

  const viewportTrackBounds = computed<Bounds>(() =>
    boundsWithin(viewStartPx.value, options.containerSizePx.value),
  );

  const visibleTrackBounds = computed<Bounds>(() => {
    const rawStartInsetPx = options.startInsetPx();
    const rawEndInsetPx = options.endInsetPx();
    const startInsetPx = rawStartInsetPx > 0 ? rawStartInsetPx : 0;
    const endInsetPx = rawEndInsetPx > 0 ? rawEndInsetPx : 0;
    if (startInsetPx === 0 && endInsetPx === 0)
      return viewportTrackBounds.value;
    return boundsWithin(
      viewStartPx.value + startInsetPx,
      options.containerSizePx.value - startInsetPx - endInsetPx,
    );
  });

  const renderedTrackBounds = computed<Bounds>(() => {
    const viewport = viewportTrackBounds.value;
    if (viewport.last < viewport.first) return EMPTY_BOUNDS;
    const overscanTracks = Math.max(0, options.overscanTracks());
    return {
      first: Math.max(0, viewport.first - overscanTracks),
      last: Math.min(
        tracks.trackCount.value - 1,
        viewport.last + overscanTracks,
      ),
    };
  });

  return {
    renderedTrackBounds,
    viewportBounds: computed(() => itemsOf(viewportTrackBounds.value)),
    visibleBounds: computed(() => itemsOf(visibleTrackBounds.value)),
    renderedBounds: computed(() => itemsOf(renderedTrackBounds.value)),
  };
}
