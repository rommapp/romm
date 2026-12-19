<script setup lang="ts">
import { computed, nextTick, ref } from "vue";
import { focusFromInput } from "@/utils/autofocus";
import RVirtualScroller from "../RVirtualScroller.vue";
import { VIRTUAL_SCROLLER_LINE_ATTRIBUTE } from "../RVirtualScrollerLine";
import RVirtualScrollerReadout from "../RVirtualScrollerReadout.story.vue";
import { EMPTY_RANGE, type ItemRange } from "../types";

const props = withDefaults(
  defineProps<{
    count?: number;
    perLine?: number;
    keepMounted?: number | null;
    block?: ScrollLogicalPosition;
    height?: number;
    overscanLines?: number;
    readout?: boolean;
  }>(),
  {
    count: 100_000,
    perLine: 4,
    keepMounted: null,
    block: "nearest",
    height: 420,
    overscanLines: 4,
    readout: true,
  },
);

const CELL = 56;
const GAP = 8;

const items = computed(() => Array.from({ length: props.count }, (_, n) => n));
const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const rootEl = ref<HTMLElement | null>(null);
const cursor = ref(0);
const keep = computed(() => props.keepMounted ?? cursor.value);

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

async function travelTo(index: number) {
  cursor.value = index;
  await nextTick();
  focusFromInput(cellOf(index), { preventScroll: true });
  scroller.value?.scrollToIndex(index, {
    block: props.block,
    inline: props.block,
  });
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

const mounted = ref({
  cells: 0,
  kept: [] as number[],
  focus: "outside the list",
});
const lineOf = (index: number) => Math.floor(index / props.perLine);

function measure() {
  const root = rootEl.value;
  if (!root) return;
  const lines = [
    ...root.querySelectorAll(`[${VIRTUAL_SCROLLER_LINE_ATTRIBUTE}]`),
  ].map((el) => Number(el.getAttribute(VIRTUAL_SCROLLER_LINE_ATTRIBUTE)));
  const [first, last] = [
    lineOf(rendered.value.first),
    lineOf(rendered.value.last),
  ];
  const focused = indexOf(document.activeElement);
  mounted.value = {
    cells: root.querySelectorAll("[data-index]").length,
    kept: lines.filter((l) => l < first || l > last),
    focus:
      focused === null
        ? "outside the list"
        : `item ${focused.toLocaleString()}`,
  };
}

const isKept = (index: number) =>
  index < rendered.value.first || index > rendered.value.last;

const rows = computed(() => [
  { name: "focus", value: mounted.value.focus },
  { name: "cursor (the Tab stop)", value: cursor.value.toLocaleString() },
  { name: "keepMounted", value: keep.value.toLocaleString() },
  {
    name: "lines kept outside the window",
    value: mounted.value.kept.length
      ? mounted.value.kept.map((l) => `line ${l.toLocaleString()}`).join(", ")
      : "none",
  },
]);

function onRendered(range: ItemRange) {
  rendered.value = range;
  void nextTick(measure);
}
</script>

<template>
  <div
    ref="rootEl"
    class="focus-demo"
    @focusin="onFocusin"
    @focusout="nextTick(measure)"
  >
    <RVirtualScrollerReadout
      v-if="readout"
      :item-count="count"
      :mounted="mounted.cells"
      :rendered="rendered"
      :viewport="viewport"
      :visible="visible"
      :rows="rows"
    />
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
          :tabindex="index === cursor ? 0 : -1"
        >
          {{ index.toLocaleString() }}
        </button>
      </template>
    </RVirtualScroller>
  </div>
</template>

<style scoped>
.focus-demo {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-4);
  max-width: 560px;
}

.focus-demo__list {
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  padding: 0 var(--r-space-2);
}

.focus-demo__cell {
  width: 100%;
  height: 100%;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-sm);
  background: var(--r-color-bg);
  color: var(--r-color-fg);
  font: inherit;
  font-size: var(--r-font-size-sm);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.focus-demo__cell[data-kept] {
  background: color-mix(in srgb, var(--r-color-brand-primary) 18%, transparent);
}

.focus-demo__cell:focus {
  outline: var(--r-focus-ring-width) solid var(--r-color-focus);
  outline-offset: calc(-1 * var(--r-focus-ring-width));
}
</style>
