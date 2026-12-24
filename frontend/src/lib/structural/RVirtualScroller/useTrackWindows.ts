import { type Ref, computed } from "vue";
import { type Bounds, EMPTY_BOUNDS } from "./types";
import type { Tracks } from "./useTracks";

export interface TrackWindowsOptions {
  tracks: Tracks;
  scrollStart: Readonly<Ref<number>>;
  containerSizePx: Readonly<Ref<number>>;
  listStartPx: Readonly<Ref<number>>;
  startInsetPx: () => number;
  endInsetPx: () => number;
  overscanTracks: () => number;
}

export function binarySearchFirstTrackIndex(
  trackCount: number,
  trackEndAtPx: (track: number) => number,
  startPx: number,
): number {
  let lo = 0;
  let hi = trackCount - 1;
  if (hi < 0) return 0;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (trackEndAtPx(mid) > startPx) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

export function binarySearchLastTrackIndex(
  trackCount: number,
  trackStartAtPx: (track: number) => number,
  endPx: number,
): number {
  let lo = 0;
  let hi = trackCount - 1;
  if (hi < 0) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1; // bias up to terminate
    if (trackStartAtPx(mid) < endPx) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

export function useTrackWindows(options: TrackWindowsOptions) {
  const { tracks } = options;

  function tracksBetween(startPx: number, sizePx: number): Bounds {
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
      tracks.trackEndAtPx,
      Math.max(0, startPx),
    );
    const last = binarySearchLastTrackIndex(
      tracks.trackCount.value,
      tracks.trackStartAtPx,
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

  // The viewport start in inner-relative coordinates: subtract whatever
  // space the prepend / sticky bands take above the inner.
  const viewStartPx = computed(
    () => options.scrollStart.value - options.listStartPx.value,
  );

  const viewportTracks = computed<Bounds>(() =>
    tracksBetween(viewStartPx.value, options.containerSizePx.value),
  );

  const visibleTracks = computed<Bounds>(() => {
    const startInsetPx = options.startInsetPx();
    const endInsetPx = options.endInsetPx();
    const startInset = startInsetPx > 0 ? startInsetPx : 0;
    const endInset = endInsetPx > 0 ? endInsetPx : 0;
    if (startInset === 0 && endInset === 0) return viewportTracks.value;
    return tracksBetween(
      viewStartPx.value + startInset,
      options.containerSizePx.value - startInset - endInset,
    );
  });

  const renderedTracks = computed<Bounds>(() => {
    const viewport = viewportTracks.value;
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
    renderedTracks,
    viewportItems: computed(() => itemsOf(viewportTracks.value)),
    visibleItems: computed(() => itemsOf(visibleTracks.value)),
    renderedItems: computed(() => itemsOf(renderedTracks.value)),
  };
}
