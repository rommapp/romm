<script setup lang="ts">
// RVirtualScroller: a windowed list with exact-offset positioning.
//
// The consumer reports every item's size (`getItemHeight`). Items group into
// lines of `perLine` cells, and lines stack along the main axis (the scroll
// direction). The scroller keeps one offset per line, so a scroll offset maps
// to a line by binary search and `scrollToIndex` writes an exact offset: no
// estimation, no drift. Only lines are mounted; ranges and `scrollToIndex`
// speak in items.
//
// Where the pieces live:
//   * useLineGeometry:   which items each line holds, and each line's offset.
//   * search:            findFirstLine / findLastLine, the binary searches.
//   * useScrollTracking: scrollTop, the viewport's size, innerOffsetTop.
//   * useViewportRanges: viewportRange, visibleRange and the rendered lines.
//   * useKeptLines:      lines mounted outside the window (focus, keepMounted).
//   * sectionLayout:     the line table when `sections` is set.
//   * renderLines:       the mounted lines, as cells (and section boxes).
//   * scrollAlign:       where `scrollToIndex` lands for each `block`.
//   * useScrollPadding:  the insets, written as CSS `scroll-padding`.
//   * RVirtualScrollerLine: one mounted line.
//
// Three ranges are exposed, all in items:
//   * `renderedRange` = items on the lines in the DOM = viewport ±
//     `overscanLines`.
//   * `viewportRange` = items whose pixel rect intersects the viewport. Drives
//     dwell-debounced prefetch.
//   * `visibleRange` = `viewportRange` minus the items behind `topInset`,
//     `bottomInset` or a pinned section header. Drives "what the user is
//     looking at right now", such as a jump bar's highlight.
//
// With `sections`, each section is a box holding its header line and body
// lines. The header is `position: sticky` inside the box: the browser pins it
// and the next box pushes it out, with no scroll-time JS.
//
// Two extension slots sit alongside the list inside the scrolling container so
// they share its scrollbar (to the left of the rows when horizontal):
//   * `#prepend`: flow content ABOVE the list. Scrolls away.
//   * `#sticky`:  flow content between `#prepend` and the list, pinned with
//                 native `position: sticky`: no JS scroll lag.
// `scrollToIndex(idx, { block, behavior, jumpBeyond })` accounts for both bands
// (the inner's offset is in the math), and keeps the target clear of the
// larger of `topInset`/`bottomInset` and the container's CSS `scroll-padding`.
//
// Performance contract:
//   * Mounted lines are absolutely positioned via `transform: translate`. The
//     inner has a main-axis size of `totalSize` px so the native scrollbar
//     reflects the whole list.
//   * Computeds re-evaluate only on scroll / resize / items changes, and each
//     scroll costs O(log n) probes.
//   * A numeric `getItemHeight` skips the offset table: positions are
//     arithmetic, so an items change costs no per-item callbacks.
import { computed, ref, watch } from "vue";
import { useReducedMotion } from "@/composables/useReducedMotion";
import RVirtualScrollerLine from "./RVirtualScrollerLine";
import {
  buildFlatLines,
  buildSectionGroups,
  mountedLines,
  type RenderSource,
  segmentOfItem,
} from "./renderLines";
import { scrollAlignTarget } from "./scrollAlign";
import type {
  ItemKey,
  ItemRange,
  ItemSize,
  OffsetShift,
  Orientation,
  RenderedGroup,
  ScrollSection,
  ScrollToIndexOptions,
} from "./types";
import { useKeptLines } from "./useKeptLines";
import { useLineGeometry } from "./useLineGeometry";
import { useScrollPadding } from "./useScrollPadding";
import { useScrollTracking } from "./useScrollTracking";
import { useViewportRanges } from "./useViewportRanges";

defineOptions({ inheritAttrs: false });

interface Props {
  /** Array of items to virtualise. The slot receives `{ item, index }`. */
  items: readonly unknown[];
  /** Main-axis size of an item in pixels: its height, or its width when
   * horizontal. A number means every item is that size and skips the offset
   * table. A function is called once per item per structural change (items
   * array swap or items.length change) and cached; if a size depends on
   * dynamic state, bump items by reference to force a recompute. In a grid a
   * line is as big as its biggest cell. */
  getItemHeight?: ItemSize | undefined;
  /** Axis-neutral alias of `getItemHeight`. Wins when both are given. */
  getItemSize?: ItemSize | undefined;
  /** The scroll direction. Horizontal lays lines out as columns, puts
   * `#prepend`, `#sticky` and `#head` to their left, and has no `pageScroll`.
   * It does not mirror for right-to-left. */
  orientation?: Orientation;
  /** Cells in each line: columns when vertical, rows when horizontal. */
  perLine?: number;
  /** Where each section's header item sits in `items`, in ascending order. A
   * header gets a line of its own, the body restarts `perLine` after it, and
   * the header pins at `topInset` (native sticky) until the next one pushes it
   * out. Give headers an opaque background. The header line is a
   * `scroll-state` container, so its content can restyle while pinned with
   * `@container scroll-state(stuck: top)` (`stuck: left` when horizontal). */
  sections?: readonly ScrollSection[] | undefined;
  /** Pixels between lines, along the main axis. */
  mainGap?: number;
  /** Pixels between the cells of a line, along the cross axis. */
  crossGap?: number;
  /** A pixel shift applied to every item after `fromIndex`, on top of the
   * offset table. For a row animating towards a height `getItemHeight`
   * already reports settled: the table stays structural and only this scalar
   * changes per frame, instead of an O(n) rebuild on each one. */
  offsetShift?: OffsetShift | undefined;
  /** Returns a stable key for an item. Defaults to the array index, which
   * re-patches every row in place when items are inserted at the front:
   * pass a content-stable key (e.g. an id) so insertions only mount the
   * genuinely-new row and existing rows keep their DOM (and their mount
   * animations don't replay). */
  getItemKey?: ((item: unknown, index: number) => ItemKey) | undefined;
  /** Lines kept mounted above and below the viewport for smooth scrolling.
   * Counted in lines, not items: in a grid each line holds `perLine` items. */
  overscanLines?: number;
  /** Container height. Number = px, string = any CSS length, undefined =
   * fill parent (the wrapper element gets `height: 100%`). When horizontal
   * the width always fills the parent. */
  height?: number | string | undefined;
  /** Natural min width of the content (rows). When the viewport is narrower
   * than this the scroller scrolls HORIZONTALLY (rows keep their full width
   * instead of squashing / clipping). The virtualised inner gets this as
   * `min-width` and the container gets `overflow-x: auto`. Number = px.
   * Vertical only. */
  minContentWidth?: number | string | undefined;
  /** Attributes for the element wrapping `#head` and the items, e.g. a
   *  `role="grid"` that must own a header row and the rows but not the
   *  `#prepend` band. */
  bodyAttrs?: Record<string, string | number | boolean | undefined> | undefined;
  lineAttrs?: Record<string, string | number | boolean | undefined> | undefined;
  keepMounted?: number | null | undefined;
  /** Follow the document's scroll instead of scrolling itself: the list
   *  grows to its full height in the page flow, and `scrollTop`, `scrollTo`
   *  and `scrollToIndex` speak in document offsets. Vertical only. */
  pageScroll?: boolean;
  /** Pixels of chrome over the viewport's top edge (the left edge when
   *  horizontal), such as a pinned toolbar. `visibleRange` leaves it out,
   *  section headers pin below it, and it becomes the scroll container's
   *  `scroll-padding`, so focus and `scrollIntoView` land clear of it. */
  topInset?: number;
  /** Pixels of fixed chrome over the viewport's bottom edge (the right edge
   *  when horizontal), such as a phone bottom nav. Left out of
   *  `visibleRange` and set as `scroll-padding`, like `topInset`. */
  bottomInset?: number;
}

const props = withDefaults(defineProps<Props>(), {
  getItemHeight: undefined,
  getItemSize: undefined,
  orientation: "vertical",
  perLine: 1,
  sections: undefined,
  mainGap: 0,
  crossGap: 0,
  overscanLines: 25,
  height: undefined,
  offsetShift: undefined,
  getItemKey: undefined,
  minContentWidth: undefined,
  bodyAttrs: undefined,
  lineAttrs: undefined,
  keepMounted: undefined,
  pageScroll: false,
  topInset: 0,
  bottomInset: 0,
});

const emit = defineEmits<{
  /** Fires whenever the viewport-visible range changes (after scroll
   * settles, on resize, on items change). `last` is inclusive, and an
   * empty range is `{ first: 0, last: -1 }`. */
  (e: "update:viewportRange", range: ItemRange): void;
  /** Fires whenever the range of items not hidden by an inset changes. */
  (e: "update:visibleRange", range: ItemRange): void;
  (e: "update:renderedRange", range: ItemRange): void;
  /** Fires when the section under the pinned header changes: its index in
   * `sections`, or -1 for the headerless lead-in or when there are none. */
  (e: "update:activeSection", index: number): void;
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

const { enabled: reducedMotion } = useReducedMotion();

const containerEl = ref<HTMLElement | null>(null);
const innerEl = ref<HTMLElement | null>(null);

const vertical = computed(() => props.orientation !== "horizontal");
const pageMode = computed(() => props.pageScroll && vertical.value);

const perLine = computed(() => Math.max(1, Math.floor(props.perLine) || 1));
const mainGap = computed(() => (props.mainGap > 0 ? props.mainGap : 0));
const crossGap = computed(() => (props.crossGap > 0 ? props.crossGap : 0));
const topInset = computed(() => (props.topInset > 0 ? props.topInset : 0));
const bottomInset = computed(() =>
  props.bottomInset > 0 ? props.bottomInset : 0,
);
const scrollPaddingVars = useScrollPadding({
  pageMode,
  start: () => topInset.value,
  end: () => bottomInset.value,
});

const geometry = useLineGeometry({
  items: () => props.items,
  sections: () => props.sections,
  perLine: () => perLine.value,
  mainGap: () => mainGap.value,
  size: () => props.getItemSize ?? props.getItemHeight ?? 0,
  offsetShift: () => props.offsetShift,
});
const { sectionLayout, totalSize } = geometry;

const { scrollTop, containerExtent, innerOffsetTop, onScroll } =
  useScrollTracking({ containerEl, innerEl, vertical, pageMode });

const {
  activeSection,
  renderedLines,
  renderedRange,
  viewportRange,
  visibleRange,
} = useViewportRanges({
  geometry,
  itemCount: () => props.items.length,
  scrollTop,
  containerExtent,
  innerOffsetTop,
  topInset: () => topInset.value,
  bottomInset: () => bottomInset.value,
  overscanLines: () => props.overscanLines,
});

const keptLines = useKeptLines({
  containerEl,
  geometry,
  items: () => props.items,
  getItemKey: () => props.getItemKey,
  keepMounted: () => props.keepMounted,
});

const lines = computed(() =>
  mountedLines(renderedLines.value, keptLines.value, geometry.lineCount.value),
);

const renderSource = (): RenderSource => ({
  geometry,
  items: props.items,
  getItemKey: props.getItemKey,
});

const renderedItems = computed(() =>
  sectionLayout.value ? [] : buildFlatLines(renderSource(), lines.value),
);

const renderedGroups = computed(() =>
  sectionLayout.value ? buildSectionGroups(renderSource(), lines.value) : [],
);

// Watch the bounds, not the range: each computed run returns a fresh object.
function onRangeChange(
  range: { value: ItemRange },
  notify: (range: ItemRange) => void,
) {
  watch(
    [() => range.value.first, () => range.value.last],
    ([first, last]) => notify({ first, last }),
    { immediate: true },
  );
}
onRangeChange(viewportRange, (r) => emit("update:viewportRange", r));
onRangeChange(visibleRange, (r) => emit("update:visibleRange", r));
onRangeChange(renderedRange, (r) => emit("update:renderedRange", r));
watch(activeSection, (index) => emit("update:activeSection", index), {
  immediate: true,
});

function cssScrollPadding(): [number, number] {
  const el = pageMode.value ? document.documentElement : containerEl.value;
  if (!el) return [0, 0];
  const style = getComputedStyle(el);
  const [start, end] = vertical.value
    ? [style.scrollPaddingTop, style.scrollPaddingBottom]
    : [style.scrollPaddingLeft, style.scrollPaddingRight];
  return [parseFloat(start) || 0, parseFloat(end) || 0];
}

function pinnedHeaderOf(index: number, line: number): number {
  const segment = segmentOfItem(geometry, index);
  return segment?.headed && line !== segment.firstLine
    ? geometry.lineSize(segment.firstLine) + mainGap.value
    : 0;
}

function jumpNear(target: number, screens: number | undefined) {
  if (screens === undefined || screens < 0) return;
  const reach = screens * containerExtent.value;
  const gap = target - scrollTop.value;
  if (Math.abs(gap) <= reach) return;
  scrollTo(target - Math.sign(gap) * reach);
}

function moveTo(
  target: number,
  { behavior, jumpBeyond }: ScrollToIndexOptions,
) {
  if (behavior !== "smooth" || reducedMotion.value) {
    scrollTo(target);
    return;
  }
  jumpNear(target, jumpBeyond);
  scrollTarget()?.scrollTo(
    vertical.value
      ? { top: target, behavior: "smooth" }
      : { left: target, behavior: "smooth" },
  );
}

function scrollToIndex(index: number, options: ScrollToIndexOptions = {}) {
  if (!containerEl.value) return;
  if (index < 0 || index >= props.items.length) return;
  const line = geometry.lineOfItem(index);
  const itemStart = innerOffsetTop.value + geometry.lineTop(line);
  if (!Number.isFinite(itemStart)) return;
  const [cssStart, cssEnd] = cssScrollPadding();
  const target = scrollAlignTarget({
    block: (vertical.value ? options.block : options.inline) ?? "start",
    itemStart,
    itemEnd: innerOffsetTop.value + geometry.lineEnd(line),
    scroll: scrollTop.value,
    extent: containerExtent.value,
    padStart: Math.max(topInset.value, cssStart) + pinnedHeaderOf(index, line),
    padEnd: Math.max(bottomInset.value, cssEnd),
  });
  if (target !== null) moveTo(target, options);
}

/** Jumps to main-axis offset `top` and updates the rendered range in the
 *  same tick, without waiting for the scroll event. */
function scrollTo(top: number) {
  if (pageMode.value) {
    window.scrollTo({ top, behavior: "instant" });
    scrollTop.value = window.scrollY;
    return;
  }
  const root = containerEl.value;
  if (!root) return;
  if (vertical.value) {
    root.scrollTop = top;
    scrollTop.value = root.scrollTop;
  } else {
    root.scrollLeft = top;
    scrollTop.value = root.scrollLeft;
  }
}

function scrollTarget(): HTMLElement | Window | null {
  return pageMode.value ? window : containerEl.value;
}

defineExpose({
  scrollToIndex,
  scrollTo,
  containerEl,
  scrollTop,
  innerOffsetTop,
  activeSection,
});

const minContentWidthCss = computed(() => {
  const w = props.minContentWidth;
  if (w === undefined || !vertical.value) return undefined;
  return typeof w === "number" ? `${w}px` : w;
});

const wrapperStyle = computed(() => {
  // The document scrolls, so the list takes its full height. Wide rows widen
  // it too, which keeps sticky content inside able to follow a sideways scroll.
  if (pageMode.value) {
    return minContentWidthCss.value
      ? { overflow: "visible", minWidth: "min-content" }
      : { overflow: "visible" };
  }
  const h = props.height;
  const height =
    h === undefined ? "100%" : typeof h === "number" ? `${h}px` : h;
  const style: Record<string, string> = { height, ...scrollPaddingVars.value };
  if (!vertical.value) {
    style.overflowX = "auto";
    style.overflowY = "hidden";
  } else if (minContentWidthCss.value) {
    // Opt into horizontal scroll (rows wider than the viewport): overrides the
    // stylesheet's `overflow-x: hidden`.
    style.overflowX = "auto";
  }
  return style;
});

const innerStyle = computed(() => {
  if (!vertical.value) {
    return {
      width: `${totalSize.value}px`,
      height: "100%",
      position: "relative",
    };
  }
  const style: Record<string, string> = {
    height: `${totalSize.value}px`,
    position: "relative",
    width: "100%",
  };
  if (minContentWidthCss.value) style.minWidth = minContentWidthCss.value;
  return style;
});

// A section's box spans its lines, so the header can only pin within it.
function groupStyle(group: RenderedGroup): Record<string, string> {
  return vertical.value
    ? { top: `${group.top}px`, height: `${group.size}px` }
    : { left: `${group.top}px`, width: `${group.size}px` };
}
</script>

<template>
  <div
    ref="containerEl"
    v-bind="$attrs"
    class="r-virtual-scroller"
    :class="{ 'r-virtual-scroller--horizontal': !vertical }"
    :style="wrapperStyle"
    @scroll.passive="onScroll"
  >
    <div
      v-if="$slots.prepend"
      class="r-virtual-scroller__prepend"
      :class="{ 'r-virtual-scroller__prepend--horizontal': !vertical }"
    >
      <slot name="prepend" />
    </div>
    <div
      v-if="$slots.sticky"
      class="r-virtual-scroller__sticky"
      :class="{ 'r-virtual-scroller__sticky--horizontal': !vertical }"
    >
      <slot name="sticky" />
    </div>
    <div
      class="r-virtual-scroller__body"
      :class="{ 'r-virtual-scroller__body--horizontal': !vertical }"
      v-bind="bodyAttrs"
    >
      <slot v-if="vertical" name="head" />
      <div v-else-if="$slots.head" class="r-virtual-scroller__head">
        <slot name="head" />
      </div>
      <div ref="innerEl" class="r-virtual-scroller__inner" :style="innerStyle">
        <template v-if="sectionLayout">
          <div
            v-for="group in renderedGroups"
            :key="group.key"
            class="r-virtual-scroller__section"
            :class="{ 'r-virtual-scroller__section--horizontal': !vertical }"
            :style="groupStyle(group)"
          >
            <RVirtualScrollerLine
              v-if="group.head"
              :line="group.head"
              :vertical="vertical"
              :per-line="perLine"
              :cross-gap="crossGap"
              :pin-at="topInset"
              :attrs="lineAttrs"
            >
              <template #default="cell">
                <slot :item="cell.item" :index="cell.index" />
              </template>
            </RVirtualScrollerLine>
            <RVirtualScrollerLine
              v-for="line in group.lines"
              :key="line.key"
              :line="line"
              :vertical="vertical"
              :per-line="perLine"
              :cross-gap="crossGap"
              :attrs="lineAttrs"
            >
              <template #default="cell">
                <slot :item="cell.item" :index="cell.index" />
              </template>
            </RVirtualScrollerLine>
          </div>
        </template>
        <RVirtualScrollerLine
          v-for="line in renderedItems"
          :key="line.key"
          :line="line"
          :vertical="vertical"
          :per-line="perLine"
          :cross-gap="crossGap"
          :attrs="lineAttrs"
        >
          <template #default="cell">
            <slot :item="cell.item" :index="cell.index" />
          </template>
        </RVirtualScrollerLine>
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
  scroll-padding-top: var(--r-virtual-scroller-inset-start, 0px);
  scroll-padding-bottom: var(--r-virtual-scroller-inset-end, 0px);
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

/* Horizontal: the bands sit left of the rows in one flex row. Nothing shrinks,
   so the container scrolls instead. */
.r-virtual-scroller--horizontal {
  display: flex;
  scroll-padding-top: 0;
  scroll-padding-bottom: 0;
  scroll-padding-left: var(--r-virtual-scroller-inset-start, 0px);
  scroll-padding-right: var(--r-virtual-scroller-inset-end, 0px);
}

.r-virtual-scroller__prepend--horizontal {
  display: flex;
  flex: none;
}

.r-virtual-scroller__sticky--horizontal {
  top: auto;
  left: 0;
  flex: none;
}

.r-virtual-scroller__head {
  flex: none;
}

.r-virtual-scroller__body--horizontal {
  display: flex;
  flex: none;
  height: 100%;
}

.r-virtual-scroller__body--horizontal > .r-virtual-scroller__inner {
  flex: none;
}

/* One box per section. Its header is in flow and sticks inside it, so the next
   section's box pushes the header out; body lines position against the box. */
.r-virtual-scroller__section {
  position: absolute;
  left: 0;
  right: 0;
}

.r-virtual-scroller__section--horizontal {
  left: auto;
  right: auto;
  top: 0;
  bottom: 0;
}

.r-virtual-scroller__item {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
}

/* A horizontal line is a column: it takes its width from its style and the
   container's full height. */
.r-virtual-scroller__item--horizontal {
  right: auto;
  bottom: 0;
}

.r-virtual-scroller__item.r-virtual-scroller__item--pinned {
  position: sticky;
  container-type: scroll-state;
  z-index: 2;
  /* The inline style sets the one offset that applies. */
  top: auto;
  left: auto;
  right: auto;
  bottom: auto;
}

.r-virtual-scroller__item--grid {
  display: flex;
}

.r-virtual-scroller__item--horizontal.r-virtual-scroller__item--grid {
  flex-direction: column;
}

/* A fixed share of the cross axis, set per line; `min-*: 0` lets a cell shrink
   below its content. */
.r-virtual-scroller__item :deep(.r-virtual-scroller__cell) {
  flex: 0 0 var(--r-virtual-scroller-cell);
  min-width: 0;
  min-height: 0;
}
</style>
