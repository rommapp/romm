<script setup lang="ts" generic="T">
// RVirtualScroller: custom windowed list with exact-offset positioning.
//
// We own the math: thicknesses are reported by the consumer per item (via
// `getItemThicknessPx`), the prefix-sum offset table is built once per items
// change, and `scrollToIndex` is `containerEl.scrollTop = ...`: no
// estimation, no drift, lands exactly on target items.
//
// A track is the strip one item takes up along the scroll axis: track `i`
// holds item `i`. Three bounds (first and last item index) are computed:
//   * `renderedBounds` = items in the DOM = viewport ± overscan. Emitted
//     as `update:renderedBounds`.
//   * `viewportBounds` = items whose pixel rect actually intersects the
//     viewport. Emitted as `update:viewportBounds`.
//   * `visibleBounds` = `viewportBounds` without the items fully behind
//     `startInsetPx` or `endInsetPx`. Emitted as `update:visibleBounds`.
//
// Two extension slots sit alongside the virtualised list inside the
// scrolling container so they share its scrollbar:
//
//   * `#prepend`: flow content rendered ABOVE the virtualised list.
//                  Use this for headers / hero panels that should
//                  scroll naturally with the rest of the content.
//   * `#sticky`  - flow content rendered BETWEEN `#prepend` and the
//                  virtualised list, with `position: sticky; top: 0`.
//                  Use this for a toolbar that should pin once the
//                  user scrolls past the prepend block. Native sticky
//                  runs on the compositor: zero JS scroll lag, no
//                  per-frame transform tracking needed.
//
// `scrollToIndex(idx, { stickyOffsetPx })` accounts for the prepend and
// sticky bands automatically (`listStartPx` is in the math).
// Pass the sticky band's height as `stickyOffsetPx` so the target item
// lands just below the pinned sticky element instead of behind it.
//
// Performance contract:
//   * Rendered items are absolutely positioned via `transform: translateY`.
//     The container has `height: <total>px` so the native scrollbar
//     reflects total content, but only ~viewport+overscan items live in
//     the DOM at any time.
//   * Computeds re-evaluate only when `scrollStartPx`, `containerSizePx` or
//     `items` changes. Binary searches make per-scroll work O(log n).
import { type ComputedRef, computed, ref, watch } from "vue";
import { buildTracks } from "./buildTracks";
import type { Bounds, ItemKey, OffsetShift } from "./types";
import { useScrollTracking } from "./useScrollTracking";
import { useTrackWindows } from "./useTrackWindows";
import { useTracks } from "./useTracks";

defineOptions({ inheritAttrs: false });

interface Bounds {
  first: number;
  last: number;
}

interface Props {
  /** Array of items to virtualise. The slot receives `{ item, index }`. */
  items: readonly T[];
  /** Returns the item's size along the scroll axis, in pixels. Called
   * once per item per structural change (items array swap or items.length
   * change). Thicknesses are cached in an offset table; if a thickness
   * depends on dynamic state, bump items by reference to force a recompute. */
  getItemThicknessPx: (item: T, index: number) => number;
  /** A pixel shift applied to every item after `fromIndex`, on top of the
   * offset table. For a row animating towards the settled thickness that
   * `getItemThicknessPx` already reports: the table stays structural and
   * only this scalar changes per frame, instead of an O(n) rebuild on
   * each one. */
  offsetShift?: OffsetShift | undefined;
  /** Returns a stable key for an item. Defaults to the array index, which
   * re-patches every row in place when items are inserted at the front:
   * pass a content-stable key (e.g. an id) so insertions only mount the
   * genuinely-new row and existing rows keep their DOM (and their mount
   * animations don't replay). */
  getItemKey?: ((item: T, index: number) => ItemKey) | undefined;
  /** Tracks kept rendered above/below the visible viewport for smooth
   * scrolling. Default 25 → ~50 extra rendered + visible. */
  overscanTracks?: number;
  /** Viewport height. Number = px, string = any CSS length, undefined =
   * fill parent (the wrapper element gets `height: 100%`). */
  height?: number | string | undefined;
  /** Natural min width of the content (rows). When the viewport is narrower
   * than this the scroller scrolls HORIZONTALLY (rows keep their full width
   * instead of squashing / clipping). The virtualised list gets this as
   * `min-width` and the container gets `overflow-x: auto`. Number = px. */
  minContentWidth?: number | string | undefined;
  /** Attributes for the element wrapping `#head` and the items, e.g. a
   *  `role="grid"` that must own a header row and the rows but not the
   *  `#prepend` band. */
  bodyAttrs?: Record<string, string | number | boolean | undefined> | undefined;
  /** Follow the document's scroll instead of scrolling itself: the list
   *  grows to its full height in the page flow, and `scrollStartPx`, `scrollTo`
   *  and `scrollToIndex` speak in document offsets. */
  pageScroll?: boolean;
  /** Pixels of chrome over the viewport's start edge, such as a pinned
   *  toolbar, that only `visibleBounds` leaves out. */
  startInsetPx?: number;
  /** Pixels of fixed chrome over the viewport's end edge, such as a
   *  phone bottom nav, that only `visibleBounds` leaves out. */
  endInsetPx?: number;
}

const props = withDefaults(defineProps<Props>(), {
  overscanTracks: 25,
  height: undefined,
  offsetShift: undefined,
  getItemKey: undefined,
  minContentWidth: undefined,
  bodyAttrs: undefined,
  pageScroll: false,
  startInsetPx: 0,
  endInsetPx: 0,
});

const emit = defineEmits<{
  /** Fires whenever the bounds of the items in the viewport change (on
   * scroll, resize or items change). `last` is inclusive, and empty bounds
   * are `{ first: 0, last: -1 }`. */
  (e: "update:viewportBounds", bounds: Bounds): void;
  /** Fires whenever the bounds of the items not hidden by an inset change. */
  (e: "update:visibleBounds", bounds: Bounds): void;
  /** Fires whenever the bounds of the items in the DOM change. */
  (e: "update:renderedBounds", bounds: Bounds): void;
}>();

defineSlots<{
  default(props: { item: T; index: number }): unknown;
  /** Flow content above the virtualised list: scrolls with the list. */
  prepend(): unknown;
  /** Flow content between `#prepend` and the list, position: sticky. */
  sticky(): unknown;
  /** Flow content right above the items, inside the `bodyAttrs` element. */
  head(): unknown;
}>();

const containerEl = ref<HTMLElement | null>(null);
const listEl = ref<HTMLElement | null>(null);

const { scrollStartPx, containerSizePx, listStartPx, onScroll } =
  useScrollTracking({
    containerEl,
    listEl,
    pageScroll: () => props.pageScroll,
  });

const tracks = useTracks({
  items: () => props.items,
  getItemThicknessPx: (item, index) => props.getItemThicknessPx(item, index),
  offsetShift: () => props.offsetShift,
});

const { renderedTrackBounds, viewportBounds, visibleBounds, renderedBounds } =
  useTrackWindows({
    tracks,
    scrollStartPx,
    containerSizePx,
    listStartPx,
    startInsetPx: () => props.startInsetPx,
    endInsetPx: () => props.endInsetPx,
    overscanTracks: () => props.overscanTracks,
  });

const renderedTracks = computed(() =>
  buildTracks(tracks, props.items, props.getItemKey, renderedTrackBounds.value),
);

// Watch first and last, not the object: each computed run returns a fresh one.
function onBoundsChange(
  bounds: ComputedRef<Bounds>,
  notify: (bounds: Bounds) => void,
) {
  watch(
    [() => bounds.value.first, () => bounds.value.last],
    ([first, last]) => notify({ first, last }),
    { immediate: true },
  );
}
onBoundsChange(viewportBounds, (bounds) =>
  emit("update:viewportBounds", bounds),
);
onBoundsChange(visibleBounds, (bounds) => emit("update:visibleBounds", bounds));
onBoundsChange(renderedBounds, (bounds) =>
  emit("update:renderedBounds", bounds),
);

const SMOOTH_SCROLL_MAX_VIEWPORTS = 3;

interface ScrollToIndexOptions {
  smooth?: boolean;
  /** Pixels of viewport to leave above the target item: typically the
   * height of the `#sticky` band, so the row lands just below the
   * pinned toolbar instead of behind it. Default 0. */
  stickyOffsetPx?: number;
}

function scrollToIndex(index: number, options: ScrollToIndexOptions = {}) {
  if (!containerEl.value) return;
  if (index < 0 || index >= props.items.length) return;
  const itemStartPx = tracks.trackStartPx(tracks.trackOf(index));
  if (!Number.isFinite(itemStartPx)) return;
  const stickyOffsetPx = options.stickyOffsetPx ?? 0;
  // The item's flow start in the scroller is `listStartPx + itemStartPx`.
  // Subtract the sticky band so the row lands below it.
  const targetPx = Math.max(
    0,
    listStartPx.value + itemStartPx - stickyOffsetPx,
  );
  // A long smooth scroll mounts every row it passes, which crashes the
  // iOS Safari tab deep into a large gallery.
  const maxSmoothPx = SMOOTH_SCROLL_MAX_VIEWPORTS * containerSizePx.value;
  if (
    options.smooth &&
    Math.abs(targetPx - scrollStartPx.value) <= maxSmoothPx
  ) {
    scrollTarget()?.scrollTo({ top: targetPx, behavior: "smooth" });
  } else {
    scrollTo(targetPx);
  }
}

/** Jumps to `startPx` and updates the rendered items in the same tick, without
 *  waiting for the scroll event. */
function scrollTo(startPx: number) {
  if (props.pageScroll) {
    window.scrollTo({ top: startPx, behavior: "instant" });
    scrollStartPx.value = window.scrollY;
    return;
  }
  const root = containerEl.value;
  if (!root) return;
  root.scrollTop = startPx;
  scrollStartPx.value = root.scrollTop;
}

function scrollTarget(): HTMLElement | Window | null {
  return props.pageScroll ? window : containerEl.value;
}

defineExpose({
  scrollToIndex,
  scrollTo,
  containerEl,
  scrollStartPx,
  listStartPx,
});

const minContentWidthCss = computed(() => {
  const w = props.minContentWidth;
  if (w === undefined) return undefined;
  return typeof w === "number" ? `${w}px` : w;
});

const wrapperStyle = computed(() => {
  // The document scrolls, so the list takes its full height. Wide rows widen
  // it too, which keeps sticky content inside able to follow a sideways scroll.
  if (props.pageScroll) {
    return minContentWidthCss.value
      ? { overflow: "visible", minWidth: "min-content" }
      : { overflow: "visible" };
  }
  const h = props.height;
  const height =
    h === undefined ? "100%" : typeof h === "number" ? `${h}px` : h;
  const style: Record<string, string> = { height };
  // Opt into horizontal scroll (rows wider than the viewport): overrides the
  // stylesheet's `overflow-x: hidden`.
  if (minContentWidthCss.value) style.overflowX = "auto";
  return style;
});

const listStyle = computed(() => {
  const style: Record<string, string> = {
    height: `${tracks.totalSizePx.value}px`,
    position: "relative",
    width: "100%",
  };
  if (minContentWidthCss.value) style.minWidth = minContentWidthCss.value;
  return style;
});
</script>

<template>
  <div
    ref="containerEl"
    v-bind="$attrs"
    class="r-virtual-scroller"
    :style="wrapperStyle"
    @scroll.passive="onScroll"
  >
    <div v-if="$slots.prepend" class="r-virtual-scroller__prepend">
      <slot name="prepend" />
    </div>
    <div v-if="$slots.sticky" class="r-virtual-scroller__sticky">
      <slot name="sticky" />
    </div>
    <div class="r-virtual-scroller__body" v-bind="bodyAttrs">
      <slot name="head" />
      <div ref="listEl" class="r-virtual-scroller__inner" :style="listStyle">
        <div
          v-for="track in renderedTracks"
          :key="track.key"
          class="r-virtual-scroller__item"
          :style="{ transform: `translateY(${track.startPx}px)` }"
        >
          <template v-for="cell in track.cells" :key="cell.key">
            <slot :item="cell.item" :index="cell.index" />
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.r-virtual-scroller {
  overflow-y: auto;
  overflow-x: hidden;
  position: relative;
  background-color: transparent;
}

.r-virtual-scroller__prepend {
  /* `display: contents` makes the wrapper invisible to layout so its
     children become layout-children of the scroller. That matters for
     `position: sticky` consumers inside `#prepend`, sticky pins
     relative to the closest scroll-context ANCESTOR (the scroller),
     but its containing block is its parent in the box tree. With a
     normal `<div>` wrapper here, sticky would un-pin once the wrapper
     scrolls past (its containing block leaves the viewport). With
     `display: contents`, the scroller itself becomes the containing
     block and sticky stays pinned for as long as the scroller has
     scroll travel. */
  display: contents;
}

.r-virtual-scroller__sticky {
  /* Native sticky: pinned by the compositor as the user scrolls past
     the prepend band. Zero JS lag. Consumers should give the slot's
     content an opaque background so virtualised rows scrolling under
     it stay visually hidden. */
  position: sticky;
  top: 0;
  z-index: 5;
}

.r-virtual-scroller__item {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
}
</style>
