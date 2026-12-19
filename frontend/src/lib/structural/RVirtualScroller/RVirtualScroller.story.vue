<script setup lang="ts">
// Story-only harness: wraps RVirtualScroller with the readout, range tints and
// method buttons the stories turn on one concept at a time.
import { useResizeObserver } from "@vueuse/core";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  useId,
  watch,
} from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";
import RVirtualScroller from "./RVirtualScroller.vue";
import RVirtualScrollerCount from "./RVirtualScrollerCount.story.vue";
import RVirtualScrollerLegend, {
  type LegendEntry,
} from "./RVirtualScrollerLegend.story.vue";
import RVirtualScrollerReadout from "./RVirtualScrollerReadout.story.vue";
import type { ItemRange, ItemSize } from "./types";

export type DemoHeightMode = "fixed" | "alternating" | "random";

type Range = ItemRange;

const props = withDefaults(
  defineProps<{
    itemCount?: number;
    heightMode?: DemoHeightMode;
    overscanLines?: number;
    height?: number;
    topInset?: number;
    bottomInset?: number;
    minContentWidth?: number;
    showPrepend?: boolean;
    showSticky?: boolean;
    showHead?: boolean;
    /** Colour each row by the range it is in. */
    tint?: boolean;
    /** Show the live readout of ranges and mounted rows. */
    stats?: boolean;
    /** Show the scrollToIndex controls. */
    methods?: boolean;
    /** The document scrolls, not the scroller (the gallery's mode). */
    pageScroll?: boolean;
    /** Fixed top bar and bottom nav over the viewport edges, sized by the insets. */
    chrome?: boolean;
    /** Blank space before the first row and after the last, as tall as the insets. */
    reserveSpace?: boolean;
    orientation?: "vertical" | "horizontal";
    perLine?: number;
    mainGap?: number;
    crossGap?: number;
    /** Rows use `heightMode`. Squares and rectangles size themselves from the
     *  cell's cross-axis width, so the size is a number (the fast path). */
    shape?: "row" | "square" | "rectangle";
  }>(),
  {
    itemCount: 200,
    heightMode: "fixed",
    overscanLines: 5,
    height: 420,
    topInset: 0,
    bottomInset: 0,
    minContentWidth: 0,
    showPrepend: false,
    showSticky: false,
    showHead: false,
    tint: false,
    stats: true,
    methods: false,
    pageScroll: false,
    chrome: false,
    reserveSpace: false,
    orientation: "vertical",
    perLine: 1,
    mainGap: 0,
    crossGap: 0,
    shape: "row",
  },
);

// Deterministic, so a given index always gets the same height.
function heightFor(mode: DemoHeightMode, i: number): number {
  if (mode === "alternating") return i % 5 === 0 ? 80 : 32;
  if (mode === "random") return 28 + (((i * 2654435761) >>> 0) % 5) * 12;
  return 44;
}

const count = ref(props.itemCount);
watch(
  () => props.itemCount,
  (n) => (count.value = n),
);

const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const viewport = ref<Range>({ first: 0, last: -1 });
const visible = ref<Range>({ first: 0, last: -1 });
const rendered = ref<Range>({ first: 0, last: -1 });
const mounted = ref(0);
const scrollTop = ref(0);
const innerOffsetTop = ref(0);
const jumpIndex = ref(Math.max(0, Math.min(2500, count.value - 1)));
const jumpBlock = ref<ScrollLogicalPosition>("start");
const jumpBehavior = ref<ScrollBehavior>("instant");
const jumpGlideMs = ref(0);
const landed = ref("none yet");
const indexId = useId();
const blockId = useId();
const behaviorId = useId();
const glideId = useId();

const items = computed(() =>
  Array.from({ length: count.value }, (_, i) => ({ id: i })),
);
const vertical = computed(() => props.orientation === "vertical");

// The container's measured cross-axis size: the width when vertical, the
// height when horizontal. Squares are sized from it.
const crossExtent = ref(0);
const cellCross = computed(() => {
  const cross = crossExtent.value || (vertical.value ? 360 : props.height);
  const gaps = (props.perLine - 1) * props.crossGap;
  return Math.max(1, (cross - gaps) / props.perLine);
});

// A number takes the scroller's fast path (no offset table); the uneven row
// modes need a function.
const itemSize = computed<ItemSize>(() => {
  if (props.shape === "square") return Math.floor(cellCross.value);
  // A 3:2 landscape rectangle, whichever way the list scrolls.
  if (props.shape === "rectangle") {
    return Math.floor(cellCross.value * (vertical.value ? 2 / 3 : 3 / 2));
  }
  if (props.heightMode === "fixed") return 44;
  const mode = props.heightMode;
  return (_: unknown, i: number) => heightFor(mode, i);
});

const lineCount = computed(() => Math.ceil(count.value / props.perLine));

const totalSize = computed(() => {
  const size = itemSize.value;
  const lines = lineCount.value;
  if (lines === 0) return 0;
  if (typeof size === "number")
    return lines * size + (lines - 1) * props.mainGap;
  let sum = (lines - 1) * props.mainGap;
  for (let l = 0; l < lines; l++) {
    let biggest = 0;
    const end = Math.min(count.value, (l + 1) * props.perLine);
    for (let i = l * props.perLine; i < end; i++) {
      biggest = Math.max(biggest, size(undefined, i));
    }
    sum += biggest;
  }
  return sum;
});

// Cells fill their line, except a plain vertical row, which sets its own
// height.
const fillCell = computed(
  () => props.shape !== "row" || props.perLine > 1 || !vertical.value,
);
// Lands the target row just below the pinned toolbar.
// The sticky band's extent along the scroll axis: its height, or its width
// when horizontal.
const stickyPx = computed(() => (vertical.value ? 48 : 64));
const stickyOffset = computed(() => (props.showSticky ? stickyPx.value : 0));
const scrollPadding = computed(() =>
  vertical.value
    ? { scrollPaddingTop: `${stickyOffset.value}px` }
    : { scrollPaddingLeft: `${stickyOffset.value}px` },
);

// An inset overlay's size along the scroll axis.
function insetStyle(px: number) {
  return vertical.value ? { height: `${px}px` } : { width: `${px}px` };
}

function rootEl(): HTMLElement | null {
  return scroller.value?.containerEl ?? null;
}

// Reads the DOM, so the readout can't drift from what is actually mounted.
function refreshDom() {
  const root = rootEl();
  if (!root) return;
  const indexes = Array.from(
    root.querySelectorAll<HTMLElement>("[data-row]"),
  ).map((el) => Number(el.dataset.index));
  mounted.value = indexes.length;
  rendered.value = indexes.length
    ? { first: Math.min(...indexes), last: Math.max(...indexes) }
    : { first: 0, last: -1 };
  scrollTop.value = props.pageScroll
    ? window.scrollY
    : vertical.value
      ? root.scrollTop
      : root.scrollLeft;
  innerOffsetTop.value = scroller.value?.innerOffsetTop ?? 0;
}

function onViewport(r: Range) {
  viewport.value = r;
  void nextTick(refreshDom);
}
function onVisible(r: Range) {
  visible.value = r;
  void nextTick(refreshDom);
}
function onScroll() {
  void nextTick(refreshDom);
}

// `containerEl` is only set once mounted, and `scroll` isn't a declared event.
function scrollSource(): HTMLElement | Window | null {
  return props.pageScroll ? window : rootEl();
}
function measureCross() {
  const root = rootEl();
  if (root)
    crossExtent.value = vertical.value ? root.clientWidth : root.clientHeight;
}
useResizeObserver(
  computed(() => scroller.value?.containerEl ?? null),
  measureCross,
);
onMounted(() => {
  scrollSource()?.addEventListener("scroll", onScroll, { passive: true });
  measureCross();
  refreshDom();
});
onBeforeUnmount(() => scrollSource()?.removeEventListener("scroll", onScroll));

function rowState(i: number): "visible" | "inset" | "overscan" {
  const v = visible.value;
  if (i >= v.first && i <= v.last) return "visible";
  const p = viewport.value;
  if (i >= p.first && i <= p.last) return "inset";
  return "overscan";
}

const LOOK = {
  visible: {
    background: "color-mix(in srgb, var(--r-color-success) 42%, transparent)",
  },
  inset: {
    background: "color-mix(in srgb, var(--r-color-warning) 50%, transparent)",
  },
  overscan: {
    background: "color-mix(in srgb, var(--r-color-info) 38%, transparent)",
  },
  cover: {
    background:
      "repeating-linear-gradient(45deg, color-mix(in srgb, var(--r-color-warning) 60%, transparent) 0 6px, transparent 6px 12px)",
  },
};

const legend = computed<LegendEntry[]>(() => [
  ...(props.tint
    ? [
        { label: "visibleRange", swatch: LOOK.visible },
        { label: "in the viewport, behind an inset", swatch: LOOK.inset },
        { label: "overscan (mounted, off screen)", swatch: LOOK.overscan },
      ]
    : []),
  ...((props.topInset > 0 || props.bottomInset > 0) && !props.chrome
    ? [{ label: "covered by topInset or bottomInset", swatch: LOOK.cover }]
    : []),
]);

function jump(requested: number) {
  if (count.value === 0) {
    landed.value = "there are no items";
    return;
  }
  // The scroller ignores an index outside the list, so clamp it here.
  const index = Math.min(Math.max(0, Math.floor(requested)), count.value - 1);
  jumpIndex.value = index;
  scroller.value?.scrollToIndex(index, {
    block: jumpBlock.value,
    inline: jumpBlock.value,
    behavior: jumpBehavior.value,
    glideMs: jumpGlideMs.value,
  });
  setTimeout(
    () => {
      refreshDom();
      const root = rootEl();
      const row = root?.querySelector<HTMLElement>(
        `[data-row][data-index="${index}"]`,
      );
      if (!root || !row) {
        landed.value = `item ${index} is not mounted`;
        return;
      }
      // In page mode the window is the viewport, so its start edge is 0.
      const rect = row.getBoundingClientRect();
      const rootRect = root.getBoundingClientRect();
      const px = Math.round(
        vertical.value
          ? rect.top - (props.pageScroll ? 0 : rootRect.top)
          : rect.left - rootRect.left,
      );
      const edge = vertical.value ? "top" : "left";
      landed.value = `item ${index} ${edge} edge sits ${px}px from the viewport ${edge}`;
    },
    Math.max(jumpGlideMs.value, jumpBehavior.value === "smooth" ? 700 : 0) + 50,
  );
}
</script>

<template>
  <div class="demo">
    <div
      v-if="chrome && topInset > 0"
      class="demo__chrome demo__chrome--top"
      :style="{ height: `${topInset}px` }"
    >
      Fixed top bar ({{ topInset }}px)
    </div>
    <div
      v-if="chrome && bottomInset > 0"
      class="demo__chrome demo__chrome--bottom"
      :style="{ height: `${bottomInset}px` }"
    >
      Fixed bottom nav ({{ bottomInset }}px)
    </div>
    <div class="demo__main" :style="{ width: vertical ? '360px' : '560px' }">
      <div class="demo__frame" :class="{ 'demo__frame--page': pageScroll }">
        <div
          v-if="reserveSpace"
          aria-hidden="true"
          class="demo__spacer"
          :style="{ height: `${topInset}px` }"
        >
          top spacer ({{ topInset }}px)
        </div>
        <RVirtualScroller
          ref="scroller"
          :items="items"
          :get-item-height="itemSize"
          :orientation="orientation"
          :per-line="perLine"
          :main-gap="mainGap"
          :cross-gap="crossGap"
          :overscan-lines="overscanLines"
          :page-scroll="pageScroll"
          :height="height"
          :top-inset="topInset"
          :bottom-inset="bottomInset"
          :min-content-width="minContentWidth || undefined"
          :style="scrollPadding"
          @update:viewport-range="onViewport"
          @update:visible-range="onVisible"
        >
          <template v-if="showPrepend" #prepend>
            <div
              class="demo__band demo__band--prepend"
              :class="{ 'demo__band--h': !vertical }"
            >
              <strong>#prepend</strong>
              <span>Scrolls away with the list</span>
            </div>
          </template>
          <template v-if="showSticky" #sticky>
            <div
              class="demo__band demo__band--sticky"
              :class="{ 'demo__band--h': !vertical }"
            >
              <strong>#sticky</strong>
              <span>Pins to the {{ vertical ? "top" : "left" }}</span>
            </div>
          </template>
          <template v-if="showHead" #head>
            <div
              class="demo__band demo__band--head"
              :class="{ 'demo__band--h': !vertical }"
            >
              <strong>#head</strong>
              <span>Sits right before the rows</span>
            </div>
          </template>
          <template #default="{ index }">
            <div
              data-row
              :data-index="index"
              class="demo__row"
              :class="[
                tint && `demo__row--${rowState(index)}`,
                shape !== 'row' && 'demo__row--tile',
                fillCell && 'demo__row--fill',
              ]"
              :style="
                fillCell
                  ? undefined
                  : { height: `${heightFor(heightMode, index)}px` }
              "
            >
              <span class="demo__index">#{{ index }}</span>
              <span v-if="tint">{{ rowState(index) }}</span>
            </div>
          </template>
        </RVirtualScroller>
        <div
          v-if="reserveSpace"
          aria-hidden="true"
          class="demo__spacer"
          :style="{ height: `${bottomInset}px` }"
        >
          bottom spacer ({{ bottomInset }}px)
        </div>
        <div
          v-if="topInset > 0 && !chrome"
          aria-hidden="true"
          class="demo__inset demo__inset--top"
          :class="{ 'demo__inset--h': !vertical }"
          :style="insetStyle(topInset)"
        />
        <div
          v-if="bottomInset > 0 && !chrome"
          aria-hidden="true"
          class="demo__inset demo__inset--bottom"
          :class="{ 'demo__inset--h': !vertical }"
          :style="insetStyle(bottomInset)"
        />
      </div>
      <RVirtualScrollerLegend :entries="legend" />
    </div>

    <div
      v-if="stats || methods"
      class="demo__side"
      :class="{ 'demo__side--sticky': pageScroll }"
      :style="pageScroll ? { top: `${topInset + 12}px` } : undefined"
    >
      <RVirtualScrollerCount v-model="count" />
      <RVirtualScrollerReadout
        v-if="stats"
        :item-count="count"
        :mounted="mounted"
        :rendered="rendered"
        :viewport="viewport"
        :visible="visible"
        :rows="[
          {
            name: 'lineCount',
            value: `${lineCount.toLocaleString()} (${perLine} per line)`,
          },
          {
            name: 'getItemHeight',
            value:
              typeof itemSize === 'number'
                ? `${itemSize}px, a number`
                : 'a function, so lineStarts is built',
          },
          { name: 'totalSize', value: `${totalSize.toLocaleString()}px` },
          { name: 'scrollTop', value: `${Math.round(scrollTop)}px` },
          { name: 'innerOffsetTop', value: `${innerOffsetTop}px` },
        ]"
      />

      <fieldset v-if="methods" class="demo__methods">
        <legend>scrollToIndex</legend>
        <div class="demo__row-controls">
          <label :for="indexId">
            Index
            <input
              :id="indexId"
              v-model.number="jumpIndex"
              type="number"
              min="0"
              :max="Math.max(0, count - 1)"
            />
          </label>
          <label :for="blockId">
            block
            <select :id="blockId" v-model="jumpBlock">
              <option value="start">start</option>
              <option value="center">center</option>
              <option value="end">end</option>
              <option value="nearest">nearest</option>
            </select>
          </label>
          <label :for="behaviorId">
            behavior
            <select :id="behaviorId" v-model="jumpBehavior">
              <option value="instant">instant</option>
              <option value="smooth">smooth</option>
            </select>
          </label>
          <label :for="glideId">
            glideMs
            <input
              :id="glideId"
              v-model.number="jumpGlideMs"
              type="number"
              min="0"
              step="50"
            />
          </label>
        </div>
        <div class="demo__row-controls">
          <RButton size="small" variant="outlined" @click="jump(jumpIndex)">
            Go to index
          </RButton>
          <RButton size="small" variant="outlined" @click="jump(0)">
            First
          </RButton>
          <RButton
            size="small"
            variant="outlined"
            @click="jump(Math.floor(count / 2))"
          >
            Middle
          </RButton>
          <RButton size="small" variant="outlined" @click="jump(count - 1)">
            Last
          </RButton>
        </div>
        <p v-if="showSticky" class="demo__note">
          scroll-padding is {{ stickyPx }}px, the sticky band's
          {{ vertical ? "height" : "width" }}.
        </p>
        <p class="demo__note">Landed: {{ landed }}</p>
      </fieldset>
    </div>
  </div>
</template>

<style scoped>
.demo {
  display: flex;
  gap: var(--r-space-5);
  align-items: flex-start;
  flex-wrap: wrap;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg);
}

.demo__main {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  width: 360px;
}

.demo__frame {
  position: relative;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  overflow: hidden;
}

/* The document scrolls, so the frame must not clip it. */
.demo__frame--page {
  overflow: visible;
}

.demo__chrome {
  position: fixed;
  left: 0;
  right: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  background: var(--r-color-panel);
  border: 1px solid var(--r-color-border-strong);
  font-weight: var(--r-font-weight-semibold);
}

.demo__chrome--top {
  top: 0;
}

.demo__chrome--bottom {
  bottom: 0;
}

.demo__spacer {
  display: flex;
  align-items: center;
  justify-content: center;
  background: repeating-linear-gradient(
    -45deg,
    var(--r-color-border) 0 2px,
    transparent 2px 10px
  );
  font-size: var(--r-font-size-xs);
}

.demo__side--sticky {
  position: sticky;
  align-self: flex-start;
  z-index: 5;
  padding: var(--r-space-3);
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
}

.demo__band {
  display: flex;
  flex-direction: column;
  justify-content: center;
  box-sizing: border-box;
  padding: 0 var(--r-space-3);
  border-bottom: 1px solid var(--r-color-border);
}

.demo__band--prepend {
  height: 96px;
  background: var(--r-color-panel);
}

.demo__band--sticky {
  height: 48px;
  background:
    linear-gradient(var(--r-color-bg-elevated), var(--r-color-bg-elevated)),
    var(--r-color-bg);
}

.demo__band--head {
  height: 32px;
  flex-direction: row;
  align-items: center;
  gap: var(--r-space-2);
  background: var(--r-color-surface);
}

/* Horizontal: a band is a full-height column with its text turned. */
.demo__band--h {
  height: 100%;
  writing-mode: vertical-rl;
  flex-direction: row;
  align-items: center;
  gap: var(--r-space-2);
  padding: var(--r-space-3) 0;
  border-bottom: none;
  border-right: 1px solid var(--r-color-border);
}

.demo__band--prepend.demo__band--h {
  width: 96px;
}

.demo__band--sticky.demo__band--h {
  width: 64px;
}

.demo__band--head.demo__band--h {
  width: 48px;
}

.demo__row {
  display: flex;
  align-items: center;
  box-sizing: border-box;
  padding: 0 var(--r-space-3);
  border-bottom: 1px solid var(--r-color-border);
}

.demo__index {
  width: 64px;
  opacity: 0.6;
}

.demo__row--visible .demo__index,
.demo__row--inset .demo__index,
.demo__row--overscan .demo__index {
  opacity: 1;
}

.demo__row--fill {
  width: 100%;
  height: 100%;
}

/* A grid cell: a framed tile that fills its share of the line. */
.demo__row--tile {
  flex-direction: column;
  justify-content: center;
  gap: var(--r-space-1);
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
}

.demo__row--tile .demo__index {
  width: auto;
}

.demo__row--visible {
  background: v-bind("LOOK.visible.background");
}

.demo__row--inset {
  background: v-bind("LOOK.inset.background");
}

.demo__row--overscan {
  background: v-bind("LOOK.overscan.background");
}

.demo__inset {
  position: absolute;
  left: 0;
  right: 0;
  pointer-events: none;
  background: v-bind("LOOK.cover.background");
}

.demo__inset--top {
  top: 0;
}

.demo__inset--bottom {
  bottom: 0;
}

/* Horizontal: the insets are the left and right edges. */
.demo__inset--h {
  top: 0;
  bottom: 0;
  left: auto;
  right: auto;
}

.demo__inset--h.demo__inset--top {
  left: 0;
}

.demo__inset--h.demo__inset--bottom {
  right: 0;
}

.demo__side {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-4);
  min-width: 300px;
}

.demo__methods {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  padding: var(--r-space-3);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
}

.demo__row-controls {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
  align-items: center;
}

.demo__row-controls input[type="number"] {
  width: 84px;
}

.demo__note {
  margin: 0;
  opacity: 0.8;
}
</style>
