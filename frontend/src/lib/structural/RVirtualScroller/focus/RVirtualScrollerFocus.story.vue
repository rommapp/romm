<script setup lang="ts">
import { computed, nextTick, ref } from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";
import { focusFromInput } from "@/utils/autofocus";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerLegend, {
  type LegendEntry,
} from "../RVirtualScrollerLegend.story.vue";
import { VIRTUAL_SCROLLER_LINE_ATTRIBUTE } from "../RVirtualScrollerLine";
import RVirtualScrollerReadout from "../RVirtualScrollerReadout.story.vue";
import { EMPTY_RANGE, type ItemRange } from "../types";
import RVirtualScrollerKept from "./RVirtualScrollerKept.story.vue";
import RVirtualScrollerKeys from "./RVirtualScrollerKeys.story.vue";

const props = withDefaults(
  defineProps<{
    count?: number;
    perLine?: number;
    block?: ScrollLogicalPosition;
    height?: number;
    overscanLines?: number;
    readout?: boolean;
    keptPanel?: boolean;
    keysPanel?: boolean;
    selected?: number | null;
    keepSelection?: boolean;
    intro?: { topic: string; juice: string; tryIt: string } | undefined;
  }>(),
  {
    count: 100_000,
    perLine: 4,
    block: "nearest",
    height: 420,
    overscanLines: 4,
    readout: false,
    keptPanel: false,
    keysPanel: false,
    selected: null,
    keepSelection: true,
    intro: undefined,
  },
);

const CELL = 56;
const GAP = 8;

const items = computed(() => Array.from({ length: props.count }, (_, n) => n));
const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const rootEl = ref<HTMLElement | null>(null);
const cursor = ref(0);
const keep = computed(() =>
  props.selected !== null && props.keepSelection
    ? props.selected
    : cursor.value,
);

const rendered = ref<ItemRange>(EMPTY_RANGE);
const viewport = ref<ItemRange>(EMPTY_RANGE);
const visible = ref<ItemRange>(EMPTY_RANGE);

const STEPS: Record<string, (from: number, page: number) => number> = {
  ArrowRight: (from) => from + 1,
  ArrowLeft: (from) => from - 1,
  ArrowDown: (from) => from + props.perLine,
  ArrowUp: (from) => from - props.perLine,
  PageDown: (from, page) => from + page,
  PageUp: (from, page) => from - page,
  Home: () => 0,
  End: () => props.count - 1,
};

const cellOf = (index: number) =>
  rootEl.value?.querySelector<HTMLElement>(`[data-index="${index}"]`) ?? null;

function indexOf(target: EventTarget | null): number | null {
  const cell =
    target instanceof HTMLElement
      ? target.closest<HTMLElement>("[data-index]")
      : null;
  return cell ? Number(cell.dataset.index) : null;
}

function reveal(index: number) {
  scroller.value?.scrollToIndex(index, {
    block: props.block,
    inline: props.block,
  });
}

async function travelTo(index: number) {
  cursor.value = index;
  await nextTick();
  focusFromInput(cellOf(index), { preventScroll: true });
  reveal(index);
}

function onKeydown(event: KeyboardEvent) {
  const step = STEPS[event.key];
  if (!step || indexOf(event.target) === null) return;
  event.preventDefault();
  const page = Math.max(
    props.perLine,
    visible.value.last - visible.value.first + 1,
  );
  const to = Math.min(props.count - 1, Math.max(0, step(cursor.value, page)));
  void travelTo(to);
}

function onFocusin(event: FocusEvent) {
  const index = indexOf(event.target);
  if (index !== null) cursor.value = index;
  void nextTick(measure);
}

const lineOf = (index: number) => Math.floor(index / props.perLine);
const windowLines = computed(() => ({
  first: lineOf(rendered.value.first),
  last: lineOf(rendered.value.last),
}));

const mounted = ref({
  cells: 0,
  kept: [] as number[],
  focus: "outside the list",
});

function measure() {
  const root = rootEl.value;
  if (!root) return;
  const lines = [
    ...root.querySelectorAll(`[${VIRTUAL_SCROLLER_LINE_ATTRIBUTE}]`),
  ].map((el) => Number(el.getAttribute(VIRTUAL_SCROLLER_LINE_ATTRIBUTE)));
  const { first, last } = windowLines.value;
  const focused = indexOf(document.activeElement);
  mounted.value = {
    cells: root.querySelectorAll("[data-index]").length,
    kept: lines.filter((l) => l < first || l > last),
    focus:
      focused === null
        ? "outside the list"
        : `item ${focused.toLocaleString()} (line ${lineOf(focused).toLocaleString()})`,
  };
}

function onRendered(range: ItemRange) {
  rendered.value = range;
  void nextTick(measure);
}

const spans = (text: string) =>
  text.split("`").map((part, i) => ({ text: part, code: i % 2 === 1 }));

const showKept = computed(() => props.keptPanel || props.readout);
const isKept = (index: number) =>
  showKept.value &&
  (index < rendered.value.first || index > rendered.value.last);

const selectionNote = ref("");

function focusSelection() {
  const index = props.selected;
  if (index === null) return;
  const cell = cellOf(index);
  if (!cell) {
    selectionNote.value = `Item ${index.toLocaleString()} is not in the DOM, so there is nothing to focus.`;
    return;
  }
  focusFromInput(cell, { preventScroll: true });
  reveal(index);
  selectionNote.value = `Focused item ${index.toLocaleString()} at once, then scrolled to it.`;
}

function backToTop() {
  scroller.value?.scrollTo(0);
  selectionNote.value = "";
}

const RING = "calc(var(--r-focus-ring-width) * 2)";
const KEPT_COLOR = "var(--r-color-brand-primary)";
const LOOK = {
  window: { background: "var(--r-color-bg)" },
  kept: {
    background: `color-mix(in srgb, ${KEPT_COLOR} 40%, var(--r-color-bg))`,
  },
  selected: { boxShadow: `inset 0 0 0 2px ${KEPT_COLOR}` },
  focused: {
    background: "color-mix(in srgb, var(--r-color-fg) 12%, var(--r-color-bg))",
    outline: `${RING} solid var(--r-color-fg)`,
    outlineOffset: `calc(-1 * ${RING})`,
  },
};

const legend = computed<LegendEntry[]>(() => [
  { label: "focused", swatch: LOOK.focused },
  { label: "mounted in the window", swatch: LOOK.window },
  ...(showKept.value
    ? [{ label: "kept outside the window", swatch: LOOK.kept }]
    : []),
  ...(props.selected !== null
    ? [{ label: "the selection", swatch: LOOK.selected }]
    : []),
]);

const rows = computed(() => [
  { name: "focus", value: mounted.value.focus },
  { name: "the Tab stop", value: `item ${cursor.value.toLocaleString()}` },
  { name: "keepMounted", value: keep.value.toLocaleString() },
]);
</script>

<template>
  <div
    ref="rootEl"
    class="focus-demo"
    @focusin="onFocusin"
    @focusout="nextTick(measure)"
  >
    <header v-if="intro" class="focus-demo__intro">
      <h3 class="focus-demo__topic">{{ intro.topic }}</h3>
      <p>
        <strong>The juice.</strong>
        <template v-for="(part, i) in spans(intro.juice)" :key="i">
          <code v-if="part.code">{{ part.text }}</code>
          <template v-else>{{ part.text }}</template>
        </template>
      </p>
      <p>
        <strong>Try it.</strong>
        <template v-for="(part, i) in spans(intro.tryIt)" :key="i">
          <code v-if="part.code">{{ part.text }}</code>
          <template v-else>{{ part.text }}</template>
        </template>
      </p>
    </header>
    <RVirtualScrollerKept
      v-if="keptPanel"
      :window="windowLines"
      :kept="mounted.kept"
      :focus="mounted.focus"
      :kept-color="KEPT_COLOR"
    />
    <RVirtualScrollerKeys
      v-if="keysPanel"
      :tab-stop="cursor"
      :focus="mounted.focus"
    />
    <div v-if="selected !== null" class="focus-demo__actions">
      <RButton size="small" variant="outlined" @click="backToTop">
        Back to the top
      </RButton>
      <RButton size="small" @click="focusSelection">
        Focus the selection
      </RButton>
      <span class="focus-demo__note" data-selection-note>
        {{ selectionNote }}
      </span>
    </div>
    <RVirtualScrollerReadout
      v-if="readout"
      :item-count="count"
      :mounted="mounted.cells"
      :rendered="rendered"
      :viewport="viewport"
      :visible="visible"
      :rows="rows"
    />
    <RVirtualScrollerLegend :entries="legend" />
    <RVirtualScroller
      ref="scroller"
      class="focus-demo__list"
      :items="items"
      :get-item-size="CELL"
      :per-line="perLine"
      :main-gap="GAP"
      :cross-gap="GAP"
      :overscan-lines="overscanLines"
      :height="height"
      :keep-mounted="keep"
      @keydown="onKeydown"
      @update:rendered-range="onRendered"
      @update:viewport-range="viewport = $event"
      @update:visible-range="visible = $event"
    >
      <template #default="{ index }">
        <button
          type="button"
          class="focus-demo__cell"
          :data-index="index"
          :data-kept="isKept(index) || undefined"
          :data-selected="index === selected || undefined"
          :tabindex="index === cursor ? 0 : -1"
        >
          {{ index.toLocaleString() }}
          <span v-if="isKept(index)" class="focus-demo__tag">kept</span>
        </button>
      </template>
    </RVirtualScroller>
  </div>
</template>

<style scoped>
.focus-demo {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  max-width: 560px;
}

.focus-demo__intro {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  font-size: var(--r-font-size-sm);
  line-height: var(--r-line-height-relaxed);
}

.focus-demo__intro p {
  margin: 0;
  color: var(--r-color-fg-secondary);
}

.focus-demo__intro strong {
  margin-inline-end: 0.3em;
  color: var(--r-color-fg);
}

.focus-demo__intro code {
  padding: 0 var(--r-space-1);
  border-radius: var(--r-radius-sm);
  background: color-mix(in srgb, var(--r-color-fg) 10%, transparent);
  color: var(--r-color-fg);
  font-size: 0.92em;
}

.focus-demo__topic {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
}

.focus-demo__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--r-space-2);
}

.focus-demo__note {
  font-size: var(--r-font-size-sm);
}

.focus-demo__list {
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  padding: 0 var(--r-space-2);
}

.focus-demo__cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-sm);
  background: v-bind("LOOK.window.background");
  color: var(--r-color-fg);
  font: inherit;
  font-size: var(--r-font-size-sm);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.focus-demo__cell[data-kept] {
  background: v-bind("LOOK.kept.background");
}

.focus-demo__cell[data-selected] {
  box-shadow: v-bind("LOOK.selected.boxShadow");
}

.focus-demo__cell:focus {
  background: v-bind("LOOK.focused.background");
  outline: v-bind("LOOK.focused.outline");
  outline-offset: v-bind("LOOK.focused.outlineOffset");
  font-weight: var(--r-font-weight-bold);
}

.focus-demo__tag {
  font-size: var(--r-font-size-xs);
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.06em;
}
</style>
