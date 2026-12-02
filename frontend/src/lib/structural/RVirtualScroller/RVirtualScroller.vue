<script setup lang="ts">
// RVirtualScroller: custom windowed list with exact-offset positioning.
//
// We own the math: heights are reported by the consumer per item (via
// `getItemHeight`), the prefix-sum offset table is built once per items
// change, and `scrollToIndex` is `containerEl.scrollTop = ...`: no
// estimation, no drift, lands exactly on target items.
//
// Two ranges are exposed:
//   * `renderedRange` = items in the DOM = viewport ± overscan. Drives
//     the slot rendering.
//   * `viewportRange` = items whose pixel rect actually intersects the
//     visible viewport. Drives consumers that care about "what the user
//     is looking at right now": AlphaStrip highlight, dwell-debounced
//     prefetch, etc.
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
// `scrollToIndex(idx, { stickyOffset })` accounts for the prepend and
// sticky bands automatically (the inner's `offsetTop` is in the math).
// Pass the sticky band's height as `stickyOffset` so the target item
// lands just below the pinned sticky element instead of behind it.
//
// Performance contract:
//   * Rendered items are absolutely positioned via `transform: translateY`.
//     The container has `height: <total>px` so the native scrollbar
//     reflects total content, but only ~viewport+overscan items live in
//     the DOM at any time.
//   * Computeds re-evaluate only on scrollTop / containerHeight / items
//     changes. Binary searches make per-scroll work O(log n).
import { useEventListener, useResizeObserver } from "@vueuse/core";
import { computed, onMounted, ref, shallowRef, watch } from "vue";

defineOptions({ inheritAttrs: false });

interface Props {
  /** Array of items to virtualise. The slot receives `{ item, index }`. */
  items: readonly unknown[];
  /** Returns the item's height in pixels. Called once per item per
   * structural change (items array swap or items.length change). Heights
   * are cached in an offset table; if a height value depends on dynamic
   * state, bump items by reference to force a recompute. */
  getItemHeight: (item: unknown, index: number) => number;
  /** A pixel shift applied to every item after `fromIndex`, on top of the
   * offset table. For a row animating towards a height `getItemHeight`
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
   *  grows to its full height in the page flow, and `scrollTop`, `scrollTo`
   *  and `scrollToIndex` speak in document offsets. */
  pageScroll?: boolean;
  /** Pixels at the bottom of the viewport obscured by fixed chrome (e.g. a
   *  phone bottom nav). Excluded from `visibleRange` without shrinking
   *  `viewportRange` or `renderedRange`. */
  bottomInset?: number;
}

const props = withDefaults(defineProps<Props>(), {
  overscan: 25,
  height: undefined,
  offsetShift: undefined,
  getItemKey: undefined,
  minContentWidth: undefined,
  bodyAttrs: undefined,
  pageScroll: false,
  bottomInset: 0,
});

const emit = defineEmits<{
  /** Fires whenever the viewport-visible range changes (after scroll
   * settles, on resize, on items change). The payload's `last` is
   * exclusive-of: a range with `first === last` means zero items. */
  (e: "update:viewportRange", range: { first: number; last: number }): void;
  /** Fires whenever the unobscured visible range (excluding `bottomInset`)
   * changes. Matches `viewportRange` when `bottomInset` is 0. */
  (e: "update:visibleRange", range: { first: number; last: number }): void;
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
const innerEl = ref<HTMLElement | null>(null);
const scrollTop = ref(0);
const containerHeight = ref(0);

// Offset table: offsets[i] = top-y of item i. offsets[N] = totalHeight.
// Size N+1 so we can answer "bottom of item i" as offsets[i+1].
const offsets = computed<number[]>(() => {
  const len = props.items.length;
  const out = new Array<number>(len + 1);
  out[0] = 0;
  for (let i = 0; i < len; i++) {
    const h = props.getItemHeight(props.items[i], i);
    out[i + 1] = out[i]! + (Number.isFinite(h) && h > 0 ? h : 0);
  }
  return out;
});

/** Top-y of item `i`, with the transient shift folded in. The shift never
 *  reorders the table: it only ever pulls the rows below a growing item back
 *  towards it, by less than that item has already grown. */
function offsetAt(offs: number[], i: number): number {
  const shift = props.offsetShift;
  return offs[i]! + (shift && i > shift.fromIndex ? shift.px : 0);
}

const totalHeight = computed(() => {
  const offs = offsets.value;
  return offsetAt(offs, offs.length - 1);
});

// `innerOffsetTop`: distance from the scroller's content top (the document's,
// in page-scroll mode) to the virtualised inner's top edge. Captures any space taken by the
// `#prepend` and `#sticky` slots above the inner. Tracked via a
// ResizeObserver and a one-shot read on each scroll so AlphaStrip /
// `scrollToIndex` math stays correct as the prepend's height changes
// (e.g. the platform InfoPanel reflowing on viewport resize).
const innerOffsetTop = ref(0);

function findFirstVisible(offs: number[], top: number): number {
  let lo = 0;
  let hi = offs.length - 2;
  if (hi < 0) return 0;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (offsetAt(offs, mid + 1) > top) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

function findLastVisible(offs: number[], bottom: number): number {
  let lo = 0;
  let hi = offs.length - 2;
  if (hi < 0) return -1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1; // bias up to terminate
    if (offsetAt(offs, mid) < bottom) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

function rangeInBounds(
  viewTop: number,
  bottom: number,
): { first: number; last: number } {
  const len = props.items.length;
  // The list is empty, the band has no height, or the list lies outside it.
  if (
    len === 0 ||
    bottom <= viewTop ||
    bottom <= 0 ||
    viewTop >= totalHeight.value
  ) {
    return { first: 0, last: -1 };
  }
  const top = Math.max(0, viewTop);
  const first = findFirstVisible(offsets.value, top);
  const last = findLastVisible(offsets.value, bottom);
  if (first > last) return { first: 0, last: -1 };
  return { first, last };
}

const viewportRange = computed<{ first: number; last: number }>(() => {
  if (containerHeight.value === 0) return { first: 0, last: -1 };
  // The viewport, in inner-relative coordinates: subtract whatever
  // space the prepend / sticky bands take above the inner.
  const viewTop = scrollTop.value - innerOffsetTop.value;
  return rangeInBounds(viewTop, viewTop + containerHeight.value);
});

const visibleRange = computed<{ first: number; last: number }>(() => {
  if (containerHeight.value === 0) return { first: 0, last: -1 };
  const inset = Number.isFinite(props.bottomInset)
    ? Math.max(0, props.bottomInset)
    : 0;
  if (inset === 0) return viewportRange.value;
  const viewTop = scrollTop.value - innerOffsetTop.value;
  return rangeInBounds(
    viewTop,
    viewTop + Math.max(0, containerHeight.value - inset),
  );
});

const renderedRange = computed<{ first: number; last: number }>(() => {
  const len = props.items.length;
  if (len === 0) return { first: 0, last: -1 };
  const v = viewportRange.value;
  if (v.last < v.first) return { first: 0, last: -1 };
  const overscan = Math.max(0, props.overscan);
  return {
    first: Math.max(0, v.first - overscan),
    last: Math.min(len - 1, v.last + overscan),
  };
});

interface RenderedEntry {
  item: unknown;
  index: number;
  top: number;
  key: string | number;
}

const renderedItems = computed<RenderedEntry[]>(() => {
  const r = renderedRange.value;
  if (r.last < r.first) return [];
  const offs = offsets.value;
  const items = props.items;
  const out: RenderedEntry[] = [];
  for (let i = r.first; i <= r.last; i++) {
    out.push({
      item: items[i],
      index: i,
      top: offsetAt(offs, i),
      key: props.getItemKey ? props.getItemKey(items[i], i) : i,
    });
  }
  return out;
});

// Scroll handling: passive listener; reads scrollTop and lets Vue's
// reactivity batch downstream computeds into the next microtask.
function onScroll(e: Event) {
  if (props.pageScroll) return;
  scrollTop.value = (e.target as HTMLElement).scrollTop;
}

function readScroll() {
  if (props.pageScroll) {
    scrollTop.value = window.scrollY;
    containerHeight.value = window.innerHeight;
    return;
  }
  const container = containerEl.value;
  if (!container) return;
  scrollTop.value = container.scrollTop;
  containerHeight.value = container.clientHeight;
}

// Container size + inner offset tracking.
function syncInnerOffset() {
  const inner = innerEl.value;
  if (!inner) return;
  innerOffsetTop.value = props.pageScroll
    ? inner.getBoundingClientRect().top + window.scrollY
    : inner.offsetTop;
}

useResizeObserver(containerEl, () => {
  readScroll();
  syncInnerOffset();
});

// Page-scroll mode: content above the list (outside its bands) can move it too.
useEventListener(
  window,
  "scroll",
  () => {
    if (props.pageScroll) scrollTop.value = window.scrollY;
  },
  { passive: true },
);
useEventListener(window, "resize", () => {
  if (!props.pageScroll) return;
  readScroll();
  syncInnerOffset();
});
useResizeObserver(
  computed(() => (props.pageScroll ? document.body : null)),
  syncInnerOffset,
);

// The siblings above the inner and the body: their height shifts `innerOffsetTop`.
const bandEls = shallowRef<HTMLElement[]>([]);
useResizeObserver(bandEls, syncInnerOffset);

onMounted(() => {
  if (!containerEl.value) return;
  readScroll();
  syncInnerOffset();

  const bands: HTMLElement[] = [];
  const inner = innerEl.value;
  for (const start of [inner, inner?.parentElement]) {
    let prev = start?.previousElementSibling;
    while (prev) {
      if (prev instanceof HTMLElement) bands.push(prev);
      prev = prev.previousElementSibling;
    }
  }
  bandEls.value = bands;
});

// Re-emit viewportRange whenever it changes. Computed memoises on
// shallow equality of its return value, but {first,last} is a fresh
// object each time, so we need a manual diff.
let lastEmittedFirst = -2;
let lastEmittedLast = -2;
watch(
  viewportRange,
  (next) => {
    if (next.first === lastEmittedFirst && next.last === lastEmittedLast) {
      return;
    }
    lastEmittedFirst = next.first;
    lastEmittedLast = next.last;
    emit("update:viewportRange", { first: next.first, last: next.last });
  },
  { immediate: true },
);

let lastEmittedVisibleFirst = -2;
let lastEmittedVisibleLast = -2;
watch(
  visibleRange,
  (next) => {
    if (
      next.first === lastEmittedVisibleFirst &&
      next.last === lastEmittedVisibleLast
    ) {
      return;
    }
    lastEmittedVisibleFirst = next.first;
    lastEmittedVisibleLast = next.last;
    emit("update:visibleRange", { first: next.first, last: next.last });
  },
  { immediate: true },
);

const SMOOTH_SCROLL_MAX_VIEWPORTS = 3;

interface ScrollToIndexOptions {
  smooth?: boolean;
  /** Pixels of viewport to leave above the target item: typically the
   * height of the `#sticky` band, so the row lands just below the
   * pinned toolbar instead of behind it. Default 0. */
  stickyOffset?: number;
}

function scrollToIndex(index: number, options: ScrollToIndexOptions = {}) {
  if (!containerEl.value) return;
  const offs = offsets.value;
  if (index < 0 || index >= offs.length - 1) return;
  const itemTop = offsetAt(offs, index);
  if (!Number.isFinite(itemTop)) return;
  const stickyOffset = options.stickyOffset ?? 0;
  // The item's flow top in the scroller is `innerOffsetTop + itemTop`.
  // Subtract the sticky band so the row lands below it.
  const target = Math.max(0, innerOffsetTop.value + itemTop - stickyOffset);
  // A long smooth scroll mounts every row it passes, which crashes the
  // iOS Safari tab deep into a large gallery.
  const maxSmooth = SMOOTH_SCROLL_MAX_VIEWPORTS * containerHeight.value;
  if (options.smooth && Math.abs(target - scrollTop.value) <= maxSmooth) {
    scrollTarget()?.scrollTo({ top: target, behavior: "smooth" });
  } else {
    scrollTo(target);
  }
}

/** Jumps to `top` and updates the rendered range in the same tick, without
 *  waiting for the scroll event. */
function scrollTo(top: number) {
  if (props.pageScroll) {
    window.scrollTo({ top, behavior: "instant" });
    scrollTop.value = window.scrollY;
    return;
  }
  const root = containerEl.value;
  if (!root) return;
  root.scrollTop = top;
  scrollTop.value = root.scrollTop;
}

function scrollTarget(): HTMLElement | Window | null {
  return props.pageScroll ? window : containerEl.value;
}

defineExpose({
  scrollToIndex,
  scrollTo,
  containerEl,
  scrollTop,
  innerOffsetTop,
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

const innerStyle = computed(() => {
  const style: Record<string, string> = {
    height: `${totalHeight.value}px`,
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
      <div ref="innerEl" class="r-virtual-scroller__inner" :style="innerStyle">
        <div
          v-for="entry in renderedItems"
          :key="entry.key"
          class="r-virtual-scroller__item"
          :style="{ transform: `translateY(${entry.top}px)` }"
        >
          <slot :item="entry.item" :index="entry.index" />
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
