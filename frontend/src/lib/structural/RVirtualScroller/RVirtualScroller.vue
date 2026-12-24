<script setup lang="ts">
// RVirtualScroller: custom windowed list with exact-offset positioning.
//
// We own the math: thicknesses are reported by the consumer per item (via
// `getItemThicknessPx`), the prefix-sum offset table is built once per items
// change, and `scrollToIndex` is `containerEl.scrollTop = ...`: no
// estimation, no drift, lands exactly on target items.
//
// Three windows are exposed:
//   * `renderedTracks` = items in the DOM = viewport ± overscan. Drives
//     the slot rendering.
//   * `viewportTracks` = items whose pixel rect actually intersects the
//     viewport. Drives dwell-debounced prefetch.
//   * `visibleTracks` = `viewportTracks` minus the items fully behind
//     `startInsetPx` or `endInsetPx`. Drives "what the user is looking at
//     right now", such as a jump bar's highlight.
//
// Two extension slots sit alongside the virtualised list inside the
// scrolling container so they share its scrollbar:
//
//   * `#prepend`: flow content rendered ABOVE the virtualised inner.
//                  Use this for headers / hero panels that should
//                  scroll naturally with the rest of the content.
//   * `#sticky`  - flow content rendered BETWEEN `#prepend` and the
//                  virtualised inner, with `position: sticky; top: 0`.
//                  Use this for a toolbar that should pin once the
//                  user scrolls past the prepend block. Native sticky
//                  runs on the compositor: zero JS scroll lag, no
//                  per-frame transform tracking needed.
//
// `scrollToIndex(idx, { stickyOffsetPx })` accounts for the prepend and
// sticky bands automatically (the inner's `offsetTop` is in the math).
// Pass the sticky band's height as `stickyOffsetPx` so the target item
// lands just below the pinned sticky element instead of behind it.
//
// Performance contract:
//   * Rendered items are absolutely positioned via `transform: translateY`.
//     The container has `height: <total>px` so the native scrollbar
//     reflects total content, but only ~viewport+overscan items live in
//     the DOM at any time.
//   * Computeds re-evaluate only on scrollStart / containerSizePx / items
//     changes. Binary searches make per-scroll work O(log n).
import { useEventListener, useResizeObserver } from "@vueuse/core";
import {
  type ComputedRef,
  computed,
  onMounted,
  ref,
  shallowRef,
  watch,
} from "vue";

defineOptions({ inheritAttrs: false });

interface Bounds {
  first: number;
  last: number;
}

interface Props {
  /** Array of items to virtualise. The slot receives `{ item, index }`. */
  items: readonly unknown[];
  /** Returns the item's thickness in pixels. Called once per item per
   * structural change (items array swap or items.length change). Thicknesses
   * are cached in an offset table; if a thickness depends on dynamic
   * state, bump items by reference to force a recompute. */
  getItemThicknessPx: (item: unknown, index: number) => number;
  /** A pixel shift applied to every item after `fromIndex`, on top of the
   * offset table. For a row animating towards a thickness `getItemThicknessPx`
   * already reports settled: the table stays structural and only this scalar
   * changes per frame, instead of an O(n) rebuild on each one. */
  offsetShift?: { fromIndex: number; px: number } | undefined;
  /** Returns a stable key for an item. Defaults to the array index, which
   * re-patches every row in place when items are inserted at the front:
   * pass a content-stable key (e.g. an id) so insertions only mount the
   * genuinely-new row and existing rows keep their DOM (and their mount
   * animations don't replay). */
  getItemKey?: ((item: unknown, index: number) => string | number) | undefined;
  /** Items kept rendered above/below the visible viewport for smooth
   * scrolling. Default 25 → ~50 extra rendered + visible. */
  overscan?: number;
  /** Viewport height. Number = px, string = any CSS length, undefined =
   * fill parent (the wrapper element gets `height: 100%`). */
  height?: number | string | undefined;
  /** Natural min width of the content (rows). When the viewport is narrower
   * than this the scroller scrolls HORIZONTALLY (rows keep their full width
   * instead of squashing / clipping). The virtualised inner gets this as
   * `min-width` and the container gets `overflow-x: auto`. Number = px. */
  minContentWidth?: number | string | undefined;
  /** Attributes for the element wrapping `#head` and the items, e.g. a
   *  `role="grid"` that must own a header row and the rows but not the
   *  `#prepend` band. */
  bodyAttrs?: Record<string, string | number | boolean | undefined> | undefined;
  /** Follow the document's scroll instead of scrolling itself: the list
   *  grows to its full height in the page flow, and `scrollStart`, `scrollTo`
   *  and `scrollToIndex` speak in document offsets. */
  pageScroll?: boolean;
  /** Pixels of chrome over the viewport's start edge, such as a pinned
   *  toolbar, that only `visibleItems` leaves out. */
  startInsetPx?: number;
  /** Pixels of fixed chrome over the viewport's end edge, such as a
   *  phone bottom nav, that only `visibleItems` leaves out. */
  endInsetPx?: number;
}

const props = withDefaults(defineProps<Props>(), {
  overscan: 25,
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
  /** Fires whenever the viewport items change (after scroll
   * settles, on resize, on items change). `last` is inclusive, and an
   * empty bounds are `{ first: 0, last: -1 }`. */
  (e: "update:viewportItems", bounds: Bounds): void;
  /** Fires whenever the items not hidden by an inset change. */
  (e: "update:visibleItems", bounds: Bounds): void;
}>();

defineSlots<{
  default(props: { item: unknown; index: number }): unknown;
  /** Flow content above the virtualised inner: scrolls with the list. */
  prepend(): unknown;
  /** Flow content between `#prepend` and the inner, position: sticky. */
  sticky(): unknown;
  /** Flow content right above the items, inside the `bodyAttrs` element. */
  head(): unknown;
}>();

const containerEl = ref<HTMLElement | null>(null);
const listEl = ref<HTMLElement | null>(null);
const scrollStart = ref(0);
const containerSizePx = ref(0);

// trackStartsPx[i] = start of track i. trackStartsPx[N] = totalSizePx.
// Size N+1 so we can answer "end of track i" as trackStartsPx[i+1].
const trackStartsPx = computed<number[]>(() => {
  const len = props.items.length;
  const out = new Array<number>(len + 1);
  out[0] = 0;
  for (let i = 0; i < len; i++) {
    const thicknessPx = props.getItemThicknessPx(props.items[i], i);
    out[i + 1] =
      out[i]! +
      (Number.isFinite(thicknessPx) && thicknessPx > 0 ? thicknessPx : 0);
  }
  return out;
});

/** Start of track `i`, with the transient shift folded in. The shift never
 *  reorders the table: it only ever pulls the rows below a growing item back
 *  towards it, by less than that item has already grown. */
function trackStartAtPx(startsPx: number[], i: number): number {
  const shift = props.offsetShift;
  return startsPx[i]! + (shift && i > shift.fromIndex ? shift.px : 0);
}

const totalSizePx = computed(() => {
  const startsPx = trackStartsPx.value;
  return trackStartAtPx(startsPx, startsPx.length - 1);
});

// `listStartPx`: distance from the scroller's content start (the document's,
// in page-scroll mode) to the virtualised inner's start edge. Captures any space taken by the
// `#prepend` and `#sticky` slots above the inner. Tracked via a
// ResizeObserver and a one-shot read on each scroll so the jump strip /
// `scrollToIndex` math stays correct as the prepend's height changes
// (e.g. the platform InfoPanel reflowing on viewport resize).
const listStartPx = ref(0);

function findFirstTrackIndex(startsPx: number[], startPx: number): number {
  let lo = 0;
  let hi = startsPx.length - 2;
  if (hi < 0) return 0;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (trackStartAtPx(startsPx, mid + 1) > startPx) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

function findLastTrackIndex(startsPx: number[], endPx: number): number {
  let lo = 0;
  let hi = startsPx.length - 2;
  if (hi < 0) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1; // bias up to terminate
    if (trackStartAtPx(startsPx, mid) < endPx) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

function tracksBetween(startPx: number, sizePx: number): Bounds {
  // The list is empty, the band has no size, or the list lies outside it.
  if (
    props.items.length === 0 ||
    sizePx <= 0 ||
    startPx + sizePx <= 0 ||
    startPx >= totalSizePx.value
  ) {
    return { first: 0, last: -1 };
  }
  const first = findFirstTrackIndex(trackStartsPx.value, Math.max(0, startPx));
  const last = findLastTrackIndex(trackStartsPx.value, startPx + sizePx);
  if (first > last) return { first: 0, last: -1 };
  return { first, last };
}

// The viewport start in inner-relative coordinates: subtract whatever
// space the prepend / sticky bands take above the inner.
const viewStartPx = computed(() => scrollStart.value - listStartPx.value);

const viewportTracks = computed<Bounds>(() =>
  tracksBetween(viewStartPx.value, containerSizePx.value),
);

const visibleTracks = computed<Bounds>(() => {
  const startInset = props.startInsetPx > 0 ? props.startInsetPx : 0;
  const endInset = props.endInsetPx > 0 ? props.endInsetPx : 0;
  if (startInset === 0 && endInset === 0) return viewportTracks.value;
  return tracksBetween(
    viewStartPx.value + startInset,
    containerSizePx.value - startInset - endInset,
  );
});

const renderedTracks = computed<Bounds>(() => {
  const len = props.items.length;
  if (len === 0) return { first: 0, last: -1 };
  const viewport = viewportTracks.value;
  if (viewport.last < viewport.first) return { first: 0, last: -1 };
  const overscan = Math.max(0, props.overscan);
  return {
    first: Math.max(0, viewport.first - overscan),
    last: Math.min(len - 1, viewport.last + overscan),
  };
});

interface DrawnTrack {
  item: unknown;
  index: number;
  startPx: number;
  key: string | number;
}

const drawnTracks = computed<DrawnTrack[]>(() => {
  const rendered = renderedTracks.value;
  if (rendered.last < rendered.first) return [];
  const startsPx = trackStartsPx.value;
  const items = props.items;
  const out: DrawnTrack[] = [];
  for (let i = rendered.first; i <= rendered.last; i++) {
    out.push({
      item: items[i],
      index: i,
      startPx: trackStartAtPx(startsPx, i),
      key: props.getItemKey ? props.getItemKey(items[i], i) : i,
    });
  }
  return out;
});

// Scroll handling: passive listener; reads scrollStart and lets Vue's
// reactivity batch downstream computeds into the next microtask.
function onScroll(e: Event) {
  if (props.pageScroll) return;
  scrollStart.value = (e.target as HTMLElement).scrollTop;
}

function readScroll() {
  if (props.pageScroll) {
    scrollStart.value = window.scrollY;
    containerSizePx.value = window.innerHeight;
    return;
  }
  const container = containerEl.value;
  if (!container) return;
  scrollStart.value = container.scrollTop;
  containerSizePx.value = container.clientHeight;
}

// Container size + inner offset tracking.
function syncListStart() {
  const list = listEl.value;
  if (!list) return;
  listStartPx.value = props.pageScroll
    ? list.getBoundingClientRect().top + window.scrollY
    : list.offsetTop;
}

useResizeObserver(containerEl, () => {
  readScroll();
  syncListStart();
});

// Page-scroll mode: content above the list (outside its bands) can move it too.
useEventListener(
  window,
  "scroll",
  () => {
    if (props.pageScroll) scrollStart.value = window.scrollY;
  },
  { passive: true },
);
useEventListener(window, "resize", () => {
  if (!props.pageScroll) return;
  readScroll();
  syncListStart();
});
useResizeObserver(
  computed(() => (props.pageScroll ? document.body : null)),
  syncListStart,
);

// The siblings above the inner and the body: their height shifts `listStartPx`.
const bandEls = shallowRef<HTMLElement[]>([]);
useResizeObserver(bandEls, syncListStart);

onMounted(() => {
  if (!containerEl.value) return;
  readScroll();
  syncListStart();

  const bands: HTMLElement[] = [];
  const list = listEl.value;
  for (const start of [list, list?.parentElement]) {
    let prev = start?.previousElementSibling;
    while (prev) {
      if (prev instanceof HTMLElement) bands.push(prev);
      prev = prev.previousElementSibling;
    }
  }
  bandEls.value = bands;
});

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
onBoundsChange(viewportTracks, (bounds) =>
  emit("update:viewportItems", bounds),
);
onBoundsChange(visibleTracks, (bounds) => emit("update:visibleItems", bounds));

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
  const startsPx = trackStartsPx.value;
  if (index < 0 || index >= startsPx.length - 1) return;
  const itemStartPx = trackStartAtPx(startsPx, index);
  if (!Number.isFinite(itemStartPx)) return;
  const stickyOffsetPx = options.stickyOffsetPx ?? 0;
  // The item's flow start in the scroller is `listStartPx + itemStartPx`.
  // Subtract the sticky band so the row lands below it.
  const target = Math.max(0, listStartPx.value + itemStartPx - stickyOffsetPx);
  // A long smooth scroll mounts every row it passes, which crashes the
  // iOS Safari tab deep into a large gallery.
  const maxSmooth = SMOOTH_SCROLL_MAX_VIEWPORTS * containerSizePx.value;
  if (options.smooth && Math.abs(target - scrollStart.value) <= maxSmooth) {
    scrollTarget()?.scrollTo({ top: target, behavior: "smooth" });
  } else {
    scrollTo(target);
  }
}

/** Jumps to `startPx` and updates the rendered window in the same tick, without
 *  waiting for the scroll event. */
function scrollTo(startPx: number) {
  if (props.pageScroll) {
    window.scrollTo({ top: startPx, behavior: "instant" });
    scrollStart.value = window.scrollY;
    return;
  }
  const root = containerEl.value;
  if (!root) return;
  root.scrollTop = startPx;
  scrollStart.value = root.scrollTop;
}

function scrollTarget(): HTMLElement | Window | null {
  return props.pageScroll ? window : containerEl.value;
}

defineExpose({
  scrollToIndex,
  scrollTo,
  containerEl,
  scrollStart,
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
    height: `${totalSizePx.value}px`,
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
          v-for="track in drawnTracks"
          :key="track.key"
          class="r-virtual-scroller__item"
          :style="{ transform: `translateY(${track.startPx}px)` }"
        >
          <slot :item="track.item" :index="track.index" />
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
