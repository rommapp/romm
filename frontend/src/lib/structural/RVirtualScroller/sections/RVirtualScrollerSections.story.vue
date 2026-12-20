<script setup lang="ts">
// Story-only harness for `sections`: builds bucketed data, draws opaque headers
// and tinted rows, and reads the scroller back so each story can show one rule.
import { useEventListener, useMutationObserver } from "@vueuse/core";
import { computed, nextTick, ref, watch } from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";
import RIcon from "@/lib/primitives/RIcon/RIcon.vue";
import { focusFromInput } from "@/utils/autofocus";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerLegend, {
  type LegendEntry,
} from "../RVirtualScrollerLegend.story.vue";
import RVirtualScrollerReadout from "../RVirtualScrollerReadout.story.vue";
import type { ItemRange } from "../types";
import RVirtualScrollerTransport, {
  SKIP_MOTIONS,
  TRANSPORT_SKIPS,
  type SkipMotion,
  type TransportSkip,
} from "./RVirtualScrollerTransport.story.vue";

export type SectionData = "alphabet" | "platforms" | "uneven" | "stress";

type Range = ItemRange;

interface HeadItem {
  kind: "head";
  label: string;
  section: number;
  count: number;
}
interface RowItem {
  kind: "row";
  n: number;
  section: number;
}
type Item = HeadItem | RowItem;

const props = withDefaults(
  defineProps<{
    data?: SectionData;
    perLine?: number;
    orientation?: "vertical" | "horizontal";
    mainGap?: number;
    crossGap?: number;
    topInset?: number;
    bottomInset?: number;
    overscanLines?: number;
    height?: number;
    headSize?: number;
    cellSize?: number;
    readout?: boolean;
    jumps?: boolean;
    /** Draws a bar over the top inset, so the inset is visible. */
    insetBar?: boolean;
    /** Outlines each section's box and writes its position and size on it. */
    xray?: boolean;
    transport?: boolean;
  }>(),
  {
    data: "alphabet",
    perLine: 1,
    orientation: "vertical",
    mainGap: 0,
    crossGap: 0,
    topInset: 0,
    bottomInset: 0,
    overscanLines: 3,
    height: 420,
    headSize: 36,
    cellSize: 44,
    readout: true,
    jumps: false,
    insetBar: false,
    xray: false,
    transport: false,
  },
);

const LOOK = {
  head: {
    background:
      "color-mix(in srgb, var(--r-color-info) 42%, var(--r-color-bg))",
  },
  headAlt: {
    background:
      "color-mix(in srgb, var(--r-color-success) 42%, var(--r-color-bg))",
  },
  row: { background: "var(--r-color-bg-elevated)" },
  rowAlt: {
    background:
      "color-mix(in srgb, var(--r-color-success) 18%, var(--r-color-bg-elevated))",
  },
  box: {
    background:
      "repeating-linear-gradient(135deg, transparent 0 6px, color-mix(in srgb, var(--r-color-info) 40%, transparent) 6px 8px)",
    outline: "2px dashed var(--r-color-info)",
    outlineOffset: "-2px",
  },
};

const legend = computed<LegendEntry[]>(() => [
  { label: "header, sections 1, 3, 5…", swatch: LOOK.head },
  { label: "header, sections 2, 4, 6…", swatch: LOOK.headAlt },
  { label: "rows, sections 1, 3, 5…", swatch: LOOK.row },
  { label: "rows, sections 2, 4, 6…", swatch: LOOK.rowAlt },
  ...(props.xray
    ? [{ label: "section box: its header cannot leave it", swatch: LOOK.box }]
    : []),
]);

const ALPHABET = Array.from({ length: 26 }, (_, i) =>
  String.fromCharCode(65 + i),
);
// Made-up consoles, so no real platform or brand is implied.
const PLATFORMS = [
  "Aurora 64",
  "Blip Station",
  "Cobalt Handheld",
  "Dune Arcade",
  "Ember Console",
  "Flux Portable",
  "Gizmo Deck",
  "Helix 3000",
  "Ion Cartridge",
  "Jade Micro",
  "Kite Pocket",
  "Lumen Cube",
  "Mosaic Pad",
  "Nova Disc",
  "Orbit Mini",
  "Pixel Forge",
  "Quartz Tab",
  "Rune Box",
  "Signal 16",
  "Tidal Pak",
  "Umbra Link",
  "Vane Duo",
  "Wisp Card",
  "Xylo Slab",
  "Yarrow Pad",
  "Zinc Cabinet",
  "Atlas Micro",
  "Beacon 32",
];
const PLATFORM_SIZES = [
  6, 43, 1, 100, 12, 2, 71, 24, 1, 88, 5, 37, 100, 3, 54, 1, 96, 18, 7, 100, 33,
  2, 61, 9, 79, 1, 45, 27,
];

// A repeatable pseudo-random size, so the stories look the same on every load.
const sizeFor = (i: number) => 3 + ((i * 7919) % 14);

const buckets = computed<{ label: string; size: number }[]>(() => {
  switch (props.data) {
    case "platforms":
      return PLATFORMS.map((label, i) => ({
        label,
        size: PLATFORM_SIZES[i] ?? 1,
      }));
    case "uneven":
      return [
        { label: "Tiny (1)", size: 1 },
        { label: "Small (2)", size: 2 },
        { label: "Big (400)", size: 400 },
        { label: "Single (1)", size: 1 },
        { label: "Medium (60)", size: 60 },
        { label: "Huge (1200)", size: 1200 },
        { label: "Last (3)", size: 3 },
      ];
    case "stress":
      return Array.from({ length: 5000 }, (_, i) => ({
        label: `Group ${i + 1}`,
        size: 10 + ((i * 13) % 21),
      }));
    default:
      return ALPHABET.map((label, i) => ({ label, size: sizeFor(i) }));
  }
});

const items = computed<Item[]>(() => {
  const out: Item[] = [];
  buckets.value.forEach(({ label, size }, section) => {
    out.push({ kind: "head", label, section, count: size });
    for (let n = 0; n < size; n++) out.push({ kind: "row", n, section });
  });
  return out;
});

const sections = computed(() => {
  let start = 0;
  return buckets.value.map(({ label, size }) => {
    const bucket = { label, start, size };
    start += size + 1;
    return bucket;
  });
});

const vertical = computed(() => props.orientation !== "horizontal");

const sizeOf = (item: unknown) =>
  (item as Item).kind === "head" ? props.headSize : props.cellSize;

const rootEl = ref<HTMLElement | null>(null);
const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const active = ref(0);
const viewport = ref<Range>({ first: 0, last: -1 });
const visible = ref<Range>({ first: 0, last: -1 });

const activeLabel = computed(
  () => sections.value[active.value]?.label ?? "(lead-in)",
);

function jumpTo(section: number) {
  const target = sections.value[section];
  if (!target) return;
  scroller.value?.scrollToIndex(target.start);
}
const go = (step: number) =>
  jumpTo(Math.min(sections.value.length - 1, Math.max(0, active.value + step)));

const heading = ref<number | null>(null);
const fromSkip = (event: Event) =>
  event.target instanceof Element &&
  event.target.closest("[data-skip]") !== null;
useEventListener(
  () => scroller.value?.containerEl,
  ["wheel", "touchstart", "pointerdown", "keydown"],
  (event: Event) => {
    if (fromSkip(event)) return;
    heading.value = null;
    keepTarget.value = undefined;
    tracing = false;
  },
  { passive: true },
);

const TRAIL_MAX = 600;
const trail = ref<number[]>([]);
const churn = ref(0);
let tracing = false;
useEventListener(
  () => scroller.value?.containerEl,
  "scrollend",
  () => (tracing = false),
  { passive: true },
);
watch(
  () => visible.value.first,
  (first) => {
    if (!tracing || trail.value.length >= TRAIL_MAX) return;
    trail.value = [...trail.value, first];
  },
);
const rowsIn = (node: Node) =>
  node instanceof Element
    ? Number(node.matches("[data-row]")) +
      node.querySelectorAll("[data-row]").length
    : 0;
useMutationObserver(
  rootEl,
  (records) => {
    if (!tracing) return;
    for (const record of records)
      for (const node of record.addedNodes) churn.value += rowsIn(node);
  },
  { childList: true, subtree: true },
);
const keepTarget = ref<number | undefined>(undefined);
const skips = computed(() => props.transport && vertical.value);

const current = computed(() => heading.value ?? active.value);
const position = computed(() => {
  const start = sections.value[current.value]?.start;
  return start === undefined ? 0 : Math.max(0, visible.value.first - start);
});
const atStart = computed(
  () => heading.value !== null || position.value <= props.perLine,
);
function seek(section: number, motion: SkipMotion = "cut") {
  heading.value = section;
  const target = sections.value[section];
  keepTarget.value = target?.start;
  if (!target) return;
  trail.value = [visible.value.first];
  churn.value = 0;
  tracing = true;
  scroller.value?.scrollToIndex(target.start, SKIP_MOTIONS[motion].options);
}

const restarts = (section: number) =>
  section === current.value && !atStart.value;
const previousOf = (section: number) =>
  restarts(section) ? section : section - 1;

const targetOf = (section: number, skip: TransportSkip) =>
  skip.back ? previousOf(section) : section + 1;

function canSkip(section: number, skip: TransportSkip): boolean {
  const target = targetOf(section, skip);
  return target >= 0 && target < sections.value.length;
}

function move(section: number, skip: TransportSkip): number {
  const target = targetOf(section, skip);
  seek(target, skip.motion);
  return target;
}

function headerLabel(section: number, skip: TransportSkip): string {
  const verb = SKIP_MOTIONS[skip.motion].verb;
  const label = sections.value[targetOf(section, skip)]?.label ?? "";
  if (skip.back && restarts(section))
    return `${verb} back to the start of ${label}`;
  return `${verb} ${skip.back ? "back " : ""}to ${label}`;
}

function panelLabel(skip: TransportSkip): string {
  const verb = SKIP_MOTIONS[skip.motion].verb;
  if (!skip.back) return `${verb} to the next section`;
  return restarts(current.value)
    ? `${verb} back to the start`
    : `${verb} to the previous section`;
}

const pad = (n: number) => String(n).padStart(2, "0");

async function skipFrom(section: number, skip: TransportSkip) {
  if (!canSkip(section, skip)) return;
  const landing = move(section, skip);
  await nextTick();
  const head = rootEl.value?.querySelector(
    `[data-head][data-section-index="${landing}"]`,
  );
  const button =
    head?.querySelector<HTMLButtonElement>(
      `[data-skip="${skip.key}"]:not(:disabled)`,
    ) ?? head?.querySelector<HTMLButtonElement>("[data-skip]:not(:disabled)");
  if (button) focusFromInput(button, { preventScroll: true });
}

// Counted from the DOM, so it shows what is mounted, not what is computed.
const mounted = ref({ boxes: 0, heads: 0, rows: 0 });
// Px of the viewport the pinned header covers, measured off the DOM.
const pinnedCover = ref(0);
function measure() {
  const root = rootEl.value;
  if (!root) return;
  mounted.value = {
    boxes: root.querySelectorAll(".r-virtual-scroller__section").length,
    heads: root.querySelectorAll("[data-head]").length,
    rows: root.querySelectorAll("[data-row]").length,
  };
  const scrollerEl = root.querySelector(".r-virtual-scroller");
  if (!scrollerEl) return;
  const start = vertical.value ? "top" : "left";
  const end = vertical.value ? "bottom" : "right";
  const pin = scrollerEl.getBoundingClientRect()[start] + props.topInset;
  const covers = [...root.querySelectorAll("[data-head]")]
    .map((el) => el.getBoundingClientRect())
    .filter((rect) => rect[start] < pin && rect[end] > pin)
    .map((rect) => Math.round(rect[end] - pin));
  pinnedCover.value = Math.max(0, ...covers);
}
</script>

<template>
  <div
    ref="rootEl"
    class="sections-demo"
    :class="{ 'sections-demo--xray': xray }"
  >
    <RVirtualScrollerTransport
      v-if="transport"
      class="sections-demo__transport"
      :tracks="sections"
      :current="current"
      :position="position"
      :label-of="panelLabel"
      :can-skip="(skip) => canSkip(current, skip)"
      @skip="(skip) => canSkip(current, skip) && move(current, skip)"
      @seek="seek"
    />
    <RVirtualScrollerReadout
      v-if="readout"
      class="sections-demo__readout"
      :item-count="items.length"
      :mounted="mounted.heads + mounted.rows"
      :viewport="viewport"
      :visible="visible"
      :trail="transport ? trail : undefined"
      :rows="[
        ...(transport
          ? [{ name: 'rows mounted by the last skip', value: `${churn}` }]
          : []),
        { name: 'activeSection', value: activeLabel },
        { name: 'pinnedCover', value: `${pinnedCover} px` },
        { name: 'sections', value: `${sections.length.toLocaleString()}` },
        { name: 'section boxes mounted', value: `${mounted.boxes}` },
        {
          name: 'headers, rows mounted',
          value: `${mounted.heads}, ${mounted.rows}`,
        },
      ]"
    />

    <RVirtualScrollerLegend class="sections-demo__legend" :entries="legend" />

    <div v-if="jumps" class="sections-demo__jumps">
      <RButton size="small" variant="outlined" @click="go(-1)">
        Previous section
      </RButton>
      <RButton size="small" variant="outlined" @click="go(1)">
        Next section
      </RButton>
      <RButton size="small" variant="outlined" @click="jumpTo(0)">
        First
      </RButton>
      <RButton
        size="small"
        variant="outlined"
        @click="jumpTo(sections.length - 1)"
      >
        Last
      </RButton>
    </div>

    <div
      class="sections-demo__frame"
      :class="{ 'sections-demo__frame--h': !vertical }"
    >
      <div
        v-if="insetBar && topInset > 0"
        class="sections-demo__inset"
        :class="{ 'sections-demo__inset--h': !vertical }"
        :style="
          vertical ? { height: `${topInset}px` } : { width: `${topInset}px` }
        "
      >
        Fixed chrome ({{ topInset }}px)
      </div>
      <RVirtualScroller
        ref="scroller"
        :items="items"
        :sections="sections"
        :get-item-size="sizeOf"
        :orientation="orientation"
        :per-line="perLine"
        :main-gap="mainGap"
        :cross-gap="crossGap"
        :top-inset="topInset"
        :bottom-inset="bottomInset"
        :overscan-lines="overscanLines"
        :height="height"
        :keep-mounted="keepTarget"
        @update:active-section="
          active = $event;
          void nextTick(measure);
        "
        @update:viewport-range="
          viewport = $event;
          void nextTick(measure);
        "
        @update:visible-range="visible = $event"
      >
        <template #default="{ item, index }">
          <div
            v-if="(item as Item).kind === 'head'"
            data-head
            class="sections-demo__head"
            :class="{
              'sections-demo__head--h': !vertical,
              'sections-demo__head--skips': skips,
            }"
            :data-section="(item as Item).section % 2"
            :data-section-index="(item as Item).section"
          >
            <span v-if="skips" class="sections-demo__track">{{
              pad((item as Item).section + 1)
            }}</span>
            <strong>{{ (item as HeadItem).label }}</strong>
            <span>{{ (item as HeadItem).count }}</span>
            <span v-if="skips" class="sections-demo__skips">
              <button
                v-for="skip in TRANSPORT_SKIPS"
                :key="skip.key"
                type="button"
                class="sections-demo__skip"
                :data-skip="skip.key"
                :disabled="!canSkip((item as Item).section, skip)"
                :aria-label="headerLabel((item as Item).section, skip)"
                :title="headerLabel((item as Item).section, skip)"
                @click="skipFrom((item as Item).section, skip)"
              >
                <RIcon :icon="skip.icon" size="18" aria-hidden="true" />
              </button>
            </span>
          </div>
          <div
            v-else
            data-row
            class="sections-demo__row"
            :class="{ 'sections-demo__row--tile': perLine > 1 }"
            :style="{ height: vertical ? `${cellSize}px` : undefined }"
            :data-section="(item as Item).section % 2"
          >
            #{{ index }}
          </div>
        </template>
      </RVirtualScroller>
    </div>
  </div>
</template>

<style scoped>
/* The scroller on the left, what it is doing on the right. */
.sections-demo {
  display: grid;
  grid-template-columns: minmax(300px, 1fr) minmax(200px, 260px);
  grid-template-rows: repeat(4, auto) 1fr;
  gap: var(--r-space-3) var(--r-space-4);
  align-items: start;
}
.sections-demo__frame {
  grid-column: 1;
  grid-row: 1 / span 5;
}
.sections-demo__transport,
.sections-demo__readout,
.sections-demo__legend,
.sections-demo__jumps {
  grid-column: 2;
}

.sections-demo__jumps {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}

.sections-demo__frame {
  position: relative;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-md);
  overflow: hidden;
}

/* A stand-in for a fixed toolbar: it covers the scroller's top edge. */
.sections-demo__inset {
  position: absolute;
  inset: 0 0 auto;
  z-index: 10;
  display: flex;
  align-items: center;
  padding-inline: var(--r-space-3);
  font-size: var(--r-font-size-xs);
  background: color-mix(
    in srgb,
    var(--r-color-warning) 35%,
    var(--r-color-bg-elevated)
  );
  pointer-events: none;
}
.sections-demo__inset--h {
  inset: 0 auto 0 0;
  writing-mode: vertical-rl;
  padding-inline: 0;
  padding-block: var(--r-space-3);
}

/* X-ray: the box a header is stuck inside, with its own top and height. The
   header can never leave this box, which is why the next one pushes it out. */
.sections-demo--xray :deep(.r-virtual-scroller__section) {
  outline: v-bind("LOOK.box.outline");
  outline-offset: v-bind("LOOK.box.outlineOffset");
  background: v-bind("LOOK.box.background");
}
.sections-demo--xray :deep(.r-virtual-scroller__section)::after {
  content: "box " attr(style);
  display: block;
  position: sticky;
  top: 44px;
  height: 0;
  padding-inline: var(--r-space-2);
  text-align: right;
  white-space: nowrap;
  font:
    10px/1 ui-monospace,
    monospace;
  pointer-events: none;
}

/* Opaque, so rows scrolling under a pinned header stay hidden. */
.sections-demo__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-3);
  height: 100%;
  padding-inline: var(--r-space-3);
  border-block: 1px solid var(--r-color-border-strong);
  background: v-bind("LOOK.head.background");
  font-size: var(--r-font-size-sm);
}
.sections-demo__head[data-section="1"] {
  background: v-bind("LOOK.headAlt.background");
}
@container scroll-state(stuck: top) {
  .sections-demo__head {
    box-shadow: var(--r-elev-2);
  }
}
@container scroll-state(stuck: left) {
  .sections-demo__head {
    box-shadow: var(--r-elev-2);
  }
}
.sections-demo__head strong {
  flex: 1;
}
.sections-demo__head--skips {
  padding-inline-end: var(--r-space-5);
}
.sections-demo__track {
  font-weight: var(--r-font-weight-bold);
  font-variant-numeric: tabular-nums;
}
.sections-demo__skips {
  display: flex;
  gap: var(--r-space-1);
}
.sections-demo__skip {
  display: grid;
  place-items: center;
  width: 28px;
  height: 26px;
  padding: 0;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
  background: var(--r-color-bg);
  color: var(--r-color-fg);
  font: inherit;
  cursor: pointer;
}
.sections-demo__skip:hover:not(:disabled) {
  border-color: var(--r-color-fg);
}
.sections-demo__skip:disabled {
  opacity: 0.4;
  cursor: default;
}
.sections-demo__skip:focus {
  outline: calc(var(--r-focus-ring-width) * 2) solid var(--r-color-fg);
  outline-offset: 1px;
}
/* A book spine: the text reads downwards, rotated 90 degrees clockwise. In a
   vertical writing mode the logical properties and the flex axes turn with it,
   so this rule sizes and pads with physical ones: the main axis runs down the
   column, the name at the top and the count at the bottom. */
.sections-demo__head--h {
  writing-mode: vertical-rl;
  flex-direction: row;
  justify-content: space-between;
  align-items: center;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  padding: var(--r-space-3) 0;
  border: 0;
  border-right: 1px solid var(--r-color-border-strong);
  overflow: hidden;
}
.sections-demo__head--h strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  letter-spacing: 0.04em;
}

.sections-demo__row {
  display: flex;
  align-items: center;
  height: 100%;
  padding-inline: var(--r-space-3);
  border-bottom: 1px solid var(--r-color-border);
  font-size: var(--r-font-size-xs);
  font-variant-numeric: tabular-nums;
  background: v-bind("LOOK.row.background");
}
.sections-demo__row[data-section="1"] {
  background: v-bind("LOOK.rowAlt.background");
}
.sections-demo__row--tile {
  justify-content: center;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-sm);
}
</style>
