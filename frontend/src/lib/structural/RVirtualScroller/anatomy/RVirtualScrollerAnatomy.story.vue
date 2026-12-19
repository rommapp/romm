<script setup lang="ts">
// Story-only X-ray harness: a real RVirtualScroller with its hidden workings
// beside it, labelled with the scroller's own names. Recomputed values are checked against the scroller.
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  useId,
} from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerLegend, {
  type LegendEntry,
} from "../RVirtualScrollerLegend.story.vue";
import RVirtualScrollerReadout from "../RVirtualScrollerReadout.story.vue";
import { findFirstLine, findLastLine } from "../search";
import type { ItemRange, SearchStep } from "../types";

export type AnatomySizeMode = "constant" | "function" | "uneven";

type Range = ItemRange;

const props = withDefaults(
  defineProps<{
    itemCount?: number;
    sizeMode?: AnatomySizeMode;
    rowSize?: number;
    overscanLines?: number;
    height?: number;
    topInset?: number;
    /** Draws the spacer and each line's transform inside the scroller. */
    xray?: boolean;
    /** A to-scale strip of the whole list beside the scroller. */
    minimap?: boolean;
    /** Colours rows by viewport and overscan, and shows the three ranges. */
    bands?: boolean;
    /** Counts the DOM nodes the scroller mounts and unmounts. */
    churn?: boolean;
    /** The offset table around the viewport, and the size-function calls. */
    offsets?: boolean;
    /** The binary search for the viewport's first and last line. */
    search?: boolean;
    /** `scrollToIndex` worked through one term at a time. */
    jump?: boolean;
    /** Height of a `#prepend` band above the list (it sets `innerOffsetTop`). */
    prependPx?: number;
    /** Height of a pinned `#sticky` band, also the scroller's `scroll-padding-top`. */
    stickyPx?: number;
  }>(),
  {
    itemCount: 10_000,
    sizeMode: "constant",
    rowSize: 44,
    overscanLines: 4,
    height: 420,
    topInset: 0,
    xray: false,
    minimap: false,
    bands: false,
    churn: false,
    offsets: false,
    search: false,
    jump: false,
    prependPx: 0,
    stickyPx: 0,
  },
);

const MAP_GHOST_LIMIT = 300;

const LOOK = {
  in: {
    background:
      "color-mix(in srgb, var(--r-color-brand-primary) 55%, var(--r-color-bg-elevated))",
  },
  over: {
    background:
      "color-mix(in srgb, var(--r-color-brand-primary) 22%, var(--r-color-bg-elevated))",
  },
  spacer: {
    background:
      "repeating-linear-gradient(135deg, transparent 0 6px, color-mix(in srgb, var(--r-color-info) 45%, transparent) 6px 8px)",
    outline: "2px dashed var(--r-color-info)",
    outlineOffset: "-2px",
  },
  line: { outline: "2px solid var(--r-color-fg)", outlineOffset: "-2px" },
  mapMounted: {
    background:
      "color-mix(in srgb, var(--r-color-brand-primary) 30%, var(--r-color-panel))",
  },
  mapViewport: { background: "var(--r-color-brand-primary)" },
};

const legend = computed<LegendEntry[]>(() => [
  ...(props.bands
    ? [
        { label: "line in the viewport", swatch: LOOK.in },
        { label: "overscan: mounted, off screen", swatch: LOOK.over },
      ]
    : []),
  ...(props.xray
    ? [
        { label: "spacer: the inner, totalSize long", swatch: LOOK.spacer },
        { label: "a mounted line, its transform beside it", swatch: LOOK.line },
      ]
    : []),
  ...(props.minimap
    ? [
        { label: "strip: mounted", swatch: LOOK.mapMounted },
        { label: "strip: what you see", swatch: LOOK.mapViewport },
      ]
    : []),
]);

const unevenSize = (i: number) => 28 + ((i * 37) % 5) * 12;
const sizeAt = (i: number) =>
  props.sizeMode === "uneven" ? unevenSize(i) : props.rowSize;

// "Swap items" bumps this so the scroller sees a new array.
const version = ref(0);
const items = computed(() => {
  void version.value;
  return Array.from({ length: props.itemCount }, (_, i) => i);
});

// The scroller's own size callback, counted. A plain number skips it entirely.
// A build is the run of calls that starts at item 0 and covers every item;
// anything after that run would be the scroll asking again.
let calls = 0;
let buildStart = 0;
const countedSize = (_item: unknown, i: number) => {
  if (i === 0) buildStart = calls;
  calls++;
  return sizeAt(i);
};
const sizeProp = computed(() =>
  props.sizeMode === "constant" ? props.rowSize : countedSize,
);
const callsTotal = ref(0);
const buildStartAt = ref(0);
const syncCalls = () => {
  callsTotal.value = calls;
  buildStartAt.value = buildStart;
};
const callsSinceBuild = computed(() => callsTotal.value - buildStartAt.value);
const buildCalls = computed(() =>
  Math.min(callsSinceBuild.value, props.itemCount),
);
const scrollCalls = computed(() =>
  Math.max(0, callsSinceBuild.value - props.itemCount),
);

// The same prefix sums the scroller keeps: starts[l] is where line l begins.
const starts = computed(() => {
  const out = new Float64Array(props.itemCount + 1);
  for (let i = 0; i < props.itemCount; i++) out[i + 1] = out[i]! + sizeAt(i);
  return out;
});
const total = computed(() => starts.value[props.itemCount] ?? 0);

const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const scrollTop = computed(() => scroller.value?.scrollTop ?? 0);

const viewport = ref<Range>({ first: 0, last: -1 });
const visible = ref<Range>({ first: 0, last: -1 });
const mounted = ref({ first: 0, last: -1, count: 0 });

const rootEl = ref<HTMLElement | null>(null);

function measure() {
  void nextTick(() => {
    const rows = rootEl.value?.querySelectorAll<HTMLElement>("[data-row]");
    if (!rows || rows.length === 0) {
      mounted.value = { first: 0, last: -1, count: 0 };
      return;
    }
    let first = Infinity;
    let last = -1;
    rows.forEach((row) => {
      const index = Number(row.dataset.index);
      first = Math.min(first, index);
      last = Math.max(last, index);
    });
    mounted.value = { first, last, count: rows.length };
  });
}

function onViewport(range: Range) {
  viewport.value = range;
  syncCalls();
  measure();
}

// A new array rebuilds lineStarts on the next render, which may not move the
// viewport range, so the counters are read again once it has rendered.
function swapItems() {
  version.value++;
  void nextTick(syncCalls);
}

// Churn: what the scroller adds to and removes from the DOM as you scroll.
const churnTotals = ref({ added: 0, removed: 0, lastAdded: 0, lastRemoved: 0 });
let observer: MutationObserver | null = null;
onMounted(() => {
  const inner = rootEl.value?.querySelector(".r-virtual-scroller__inner");
  if (!inner) return;
  observer = new MutationObserver((records) => {
    let added = 0;
    let removed = 0;
    for (const record of records) {
      added += record.addedNodes.length;
      removed += record.removedNodes.length;
    }
    const totals = churnTotals.value;
    churnTotals.value = {
      added: totals.added + added,
      removed: totals.removed + removed,
      lastAdded: added,
      lastRemoved: removed,
    };
  });
  observer.observe(inner, { childList: true });
});
onBeforeUnmount(() => observer?.disconnect());
const resetChurn = () => {
  churnTotals.value = { added: 0, removed: 0, lastAdded: 0, lastRemoved: 0 };
};

// The scroller's own searches (search.ts), run over the same offsets, with each
// probe recorded. perLine is 1 here, so a line is an item.
const innerOffsetTop = computed(() => scroller.value?.innerOffsetTop ?? 0);
const viewStart = computed(() => scrollTop.value - innerOffsetTop.value);
const lineEnd = (line: number) => starts.value[line + 1]!;
const lineTop = (line: number) => starts.value[line]!;

function traced(run: (onStep: (step: SearchStep) => void) => number) {
  const steps: SearchStep[] = [];
  const line = run((step) => steps.push(step));
  return { line, steps };
}

const firstTrace = computed(() =>
  props.itemCount === 0
    ? null
    : traced((onStep) =>
        findFirstLine(
          props.itemCount,
          lineEnd,
          Math.max(0, viewStart.value),
          onStep,
        ),
      ),
);
const lastTrace = computed(() =>
  props.itemCount === 0
    ? null
    : traced((onStep) =>
        findLastLine(
          props.itemCount,
          lineTop,
          viewStart.value + props.height,
          onStep,
        ),
      ),
);
const traceMatches = computed(
  () =>
    firstTrace.value !== null &&
    firstTrace.value.line === viewport.value.first &&
    lastTrace.value?.line === viewport.value.last,
);

function jumpToPx(px: number) {
  scroller.value?.scrollTo(px);
}
const maxScroll = computed(() => Math.max(0, total.value - props.height));

// The offset table around the first visible line.
const tableRows = computed(() => {
  if (props.itemCount === 0) return [];
  const from = Math.max(0, viewport.value.first - 1);
  const to = Math.min(props.itemCount - 1, from + 7);
  const rows = [];
  for (let line = from; line <= to; line++) {
    rows.push({
      line,
      size: sizeAt(line),
      start: starts.value[line]!,
      end: starts.value[line + 1]!,
    });
  }
  return rows;
});

// To-scale strip: every line is a tick when the list is short enough to draw.
const mapRatio = (px: number) =>
  total.value === 0 ? 0 : (px / total.value) * props.height;
const ghosts = computed(() =>
  props.itemCount > MAP_GHOST_LIMIT
    ? []
    : Array.from({ length: props.itemCount }, (_, i) => ({
        i,
        top: mapRatio(starts.value[i]!),
        height: Math.max(1, mapRatio(sizeAt(i)) - 1),
      })),
);
const mountedRect = computed(() => {
  if (mounted.value.last < 0) return { top: 0, height: 0 };
  const top = mapRatio(starts.value[mounted.value.first]!);
  const end = mapRatio(starts.value[mounted.value.last + 1]!);
  return { top, height: Math.max(3, end - top) };
});
const viewportRect = computed(() => ({
  top: mapRatio(scrollTop.value),
  height: Math.max(3, mapRatio(props.height)),
}));

// scrollToIndex, term by term. Each term is a line of the function in
// RVirtualScroller.vue, recomputed from the same offsets.
const indexId = useId();
const smoothId = useId();
const jumpIndex = ref(Math.floor(props.itemCount / 2));
const jumpSmooth = ref(false);
const jumpClamped = computed(() =>
  Math.min(Math.max(0, Math.floor(jumpIndex.value) || 0), props.itemCount - 1),
);
const jumpTerms = computed(() => {
  const index = jumpClamped.value;
  const itemTop = props.itemCount === 0 ? 0 : lineTop(index);
  const target = Math.max(
    0,
    itemTop + innerOffsetTop.value - Math.max(props.topInset, props.stickyPx),
  );
  return { index, itemTop, target };
});
const jumped = ref<{ target: number; landedAt: number | null } | null>(null);

function runJump() {
  const { index, target } = jumpTerms.value;
  scroller.value?.scrollToIndex(index, {
    behavior: jumpSmooth.value ? "smooth" : "instant",
  });
  jumped.value = { target, landedAt: null };
  // The row's top edge, measured from the scroller's own top edge.
  setTimeout(
    () => {
      const row = rootEl.value?.querySelector<HTMLElement>(
        `[data-index="${index}"]`,
      );
      const box = rootEl.value?.querySelector(".r-virtual-scroller");
      if (!row || !box || !jumped.value) return;
      jumped.value = {
        target,
        landedAt:
          row.getBoundingClientRect().top - box.getBoundingClientRect().top,
      };
    },
    jumpSmooth.value ? 700 : 50,
  );
}

const role = (index: number) =>
  index >= viewport.value.first && index <= viewport.value.last ? "in" : "over";

const px = (n: number) => `${Math.round(n).toLocaleString()}px`;
</script>

<template>
  <div ref="rootEl" class="anatomy" :class="{ 'anatomy--xray': xray }">
    <div class="anatomy__stage">
      <div class="anatomy__frame" :style="{ height: `${height}px` }">
        <div
          v-if="topInset > 0"
          class="anatomy__inset"
          :style="{ height: `${topInset}px` }"
        >
          Fixed chrome ({{ topInset }}px)
        </div>
        <RVirtualScroller
          ref="scroller"
          :items="items"
          :get-item-size="sizeProp"
          :overscan-lines="overscanLines"
          :height="height"
          :top-inset="topInset"
          :style="{ scrollPaddingTop: `${stickyPx}px` }"
          @update:viewport-range="onViewport"
          @update:visible-range="visible = $event"
        >
          <template v-if="prependPx > 0" #prepend>
            <div class="anatomy__band" :style="{ height: `${prependPx}px` }">
              #prepend ({{ prependPx }}px): scrolls away
            </div>
          </template>
          <template v-if="stickyPx > 0" #sticky>
            <div
              class="anatomy__band anatomy__band--sticky"
              :style="{ height: `${stickyPx}px` }"
            >
              #sticky ({{ stickyPx }}px): pinned
            </div>
          </template>
          <template #default="{ index }">
            <div
              data-row
              :data-index="index"
              class="anatomy__row"
              :class="bands ? `anatomy__row--${role(index)}` : undefined"
              :style="{ height: `${sizeAt(index)}px` }"
            >
              <span>#{{ index }}</span>
              <span class="anatomy__row-size">{{ sizeAt(index) }}px</span>
            </div>
          </template>
        </RVirtualScroller>
      </div>

      <div
        v-if="minimap"
        class="anatomy__map"
        :style="{ height: `${height}px` }"
        aria-hidden="true"
      >
        <i
          v-for="ghost in ghosts"
          :key="ghost.i"
          class="anatomy__tick"
          :class="{
            'anatomy__tick--on':
              ghost.i >= mounted.first && ghost.i <= mounted.last,
          }"
          :style="{ top: `${ghost.top}px`, height: `${ghost.height}px` }"
        />
        <div
          class="anatomy__zone anatomy__zone--mounted"
          :style="{
            top: `${mountedRect.top}px`,
            height: `${mountedRect.height}px`,
          }"
        />
        <div
          class="anatomy__zone anatomy__zone--viewport"
          :style="{
            top: `${viewportRect.top}px`,
            height: `${viewportRect.height}px`,
          }"
        />
      </div>

      <div class="anatomy__side">
        <RVirtualScrollerReadout
          :item-count="itemCount"
          :mounted="mounted.count"
          :rendered="mounted"
          :viewport="viewport"
          :visible="bands ? visible : undefined"
          :rows="[
            { name: 'totalSize', value: px(total) },
            { name: 'scrollTop', value: px(scrollTop) },
            { name: 'innerOffsetTop', value: px(innerOffsetTop) },
          ]"
        />

        <RVirtualScrollerLegend :entries="legend" />

        <p v-if="minimap" class="anatomy__legend">
          The strip is the whole list to scale. Each tick is a line<template
            v-if="itemCount > MAP_GHOST_LIMIT"
            >. Above {{ MAP_GHOST_LIMIT }} lines the ticks are too small to
            draw</template
          >.
        </p>

        <section v-if="churn" class="anatomy__panel">
          <h4>Churn: DOM nodes added and removed</h4>
          <dl class="anatomy__stats">
            <div>
              <dt>Last scroll step</dt>
              <dd>
                +{{ churnTotals.lastAdded }} / -{{ churnTotals.lastRemoved }}
              </dd>
            </div>
            <div>
              <dt>Since reset</dt>
              <dd>+{{ churnTotals.added }} / -{{ churnTotals.removed }}</dd>
            </div>
          </dl>
          <RButton size="small" variant="outlined" @click="resetChurn">
            Reset
          </RButton>
        </section>

        <section v-if="offsets" class="anatomy__panel">
          <h4>lineStarts (useLineGeometry.ts)</h4>
          <table class="anatomy__table">
            <thead>
              <tr>
                <th>line</th>
                <th>size</th>
                <th>lineTop(line)</th>
                <th>lineEnd(line)</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in tableRows"
                :key="row.line"
                :class="{ anatomy__hit: row.line === viewport.first }"
              >
                <td>{{ row.line }}</td>
                <td>{{ row.size }}</td>
                <td>{{ row.start }}</td>
                <td>{{ row.end }}</td>
              </tr>
            </tbody>
          </table>
          <dl class="anatomy__stats">
            <div>
              <dt>getItemSize calls to build lineStarts</dt>
              <dd data-calls-build>{{ buildCalls.toLocaleString() }}</dd>
            </div>
            <div>
              <dt>getItemSize calls since, while scrolling</dt>
              <dd data-calls-scroll>
                {{ scrollCalls.toLocaleString() }}
              </dd>
            </div>
          </dl>
          <p class="anatomy__note">
            {{
              sizeMode === "constant"
                ? "A numeric getItemSize needs no lineStarts: lineTop(l) is l * size."
                : "lineStarts is built once per new items array. Scrolling only reads it."
            }}
          </p>
          <RButton size="small" variant="outlined" @click="swapItems">
            New items array
          </RButton>
        </section>

        <section v-if="search" class="anatomy__panel">
          <h4>findFirstLine and findLastLine (search.ts)</h4>
          <div class="anatomy__jumps">
            <RButton size="small" variant="outlined" @click="jumpToPx(0)">
              Top
            </RButton>
            <RButton
              size="small"
              variant="outlined"
              @click="jumpToPx(maxScroll / 2)"
            >
              Middle
            </RButton>
            <RButton
              size="small"
              variant="outlined"
              @click="jumpToPx(maxScroll * 0.9)"
            >
              90%
            </RButton>
            <RButton
              size="small"
              variant="outlined"
              @click="jumpToPx(maxScroll)"
            >
              Bottom
            </RButton>
          </div>
          <template v-if="sizeMode === 'constant'">
            <p class="anatomy__note">
              A numeric getItemSize needs no lineStarts, so each probe is
              arithmetic. The line is
              <code
                >floor({{ Math.round(scrollTop) }} / {{ rowSize }}) =
                {{ Math.floor(scrollTop / rowSize) }}</code
              >
            </p>
          </template>
          <template v-else-if="firstTrace">
            <p class="anatomy__note">
              <code>findFirstLine</code> wants the first line whose
              <code>lineEnd</code> is past
              <code>viewStart = {{ Math.round(viewStart) }}</code> (scrollTop
              minus innerOffsetTop). Each step probes <code>mid</code> and
              discards half.
            </p>
            <table class="anatomy__table" data-trace>
              <thead>
                <tr>
                  <th>lo</th>
                  <th>hi</th>
                  <th>mid</th>
                  <th>lineEnd(mid)</th>
                  <th>go</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(step, n) in firstTrace.steps" :key="n">
                  <td>{{ step.lo }}</td>
                  <td>{{ step.hi }}</td>
                  <td>{{ step.mid }}</td>
                  <td>{{ step.probe }}</td>
                  <td>{{ step.goesRight ? "after mid" : "mid or before" }}</td>
                </tr>
              </tbody>
            </table>
            <dl class="anatomy__stats">
              <div class="anatomy__stat--hot">
                <dt>findFirstLine returned</dt>
                <dd>{{ firstTrace.line }}</dd>
              </div>
              <div>
                <dt>Steps taken</dt>
                <dd>{{ firstTrace.steps.length }}</dd>
              </div>
              <div>
                <dt>A linear scan would check</dt>
                <dd>up to {{ itemCount.toLocaleString() }}</dd>
              </div>
              <div>
                <dt>findLastLine returned</dt>
                <dd>
                  {{ lastTrace?.line }} in {{ lastTrace?.steps.length }} steps
                </dd>
              </div>
            </dl>
            <p class="anatomy__note" data-match>
              {{
                traceMatches
                  ? "Matches the scroller's own viewportRange."
                  : "Does not match viewportRange yet."
              }}
            </p>
          </template>
        </section>

        <section v-if="jump" class="anatomy__panel">
          <h4>scrollToIndex (RVirtualScroller.vue)</h4>
          <div class="anatomy__jumps">
            <label class="anatomy__field" :for="indexId">
              index
              <input
                :id="indexId"
                v-model.number="jumpIndex"
                type="number"
                min="0"
                :max="Math.max(0, itemCount - 1)"
              />
            </label>
            <label class="anatomy__field" :for="smoothId">
              <input :id="smoothId" v-model="jumpSmooth" type="checkbox" />
              smooth
            </label>
            <RButton size="small" variant="outlined" @click="runJump">
              scrollToIndex({{ jumpTerms.index }})
            </RButton>
          </div>
          <table class="anatomy__table" data-jump>
            <thead>
              <tr>
                <th>term</th>
                <th>code</th>
                <th>value</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>the line holding the item</td>
                <td>lineOfItem(index)</td>
                <td>{{ jumpTerms.index }}</td>
              </tr>
              <tr>
                <td>where that line starts</td>
                <td>lineTop(line)</td>
                <td>{{ jumpTerms.itemTop }}</td>
              </tr>
              <tr>
                <td>+ space above the list</td>
                <td>innerOffsetTop</td>
                <td>{{ innerOffsetTop }}</td>
              </tr>
              <tr>
                <td>- band the row must clear</td>
                <td>max(topInset, scroll-padding-top)</td>
                <td>{{ Math.max(topInset, stickyPx) }}</td>
              </tr>
              <tr class="anatomy__hit">
                <td>= the offset to scroll to</td>
                <td>max(0, ...)</td>
                <td data-jump-target>{{ jumpTerms.target }}</td>
              </tr>
              <tr>
                <td>written with</td>
                <td>scrollTo(target)</td>
                <td>scrollTop = {{ Math.round(scrollTop) }}</td>
              </tr>
              <tr v-if="jumped">
                <td>row's top edge, from the viewport's top</td>
                <td>measured</td>
                <td data-jump-landed>
                  {{
                    jumped.landedAt === null
                      ? "..."
                      : Math.round(jumped.landedAt)
                  }}
                </td>
              </tr>
            </tbody>
          </table>
          <p class="anatomy__note">
            No row is measured and nothing is estimated: the jump is one lookup
            in <code>lineStarts</code> and a subtraction, so row
            {{ jumpTerms.index.toLocaleString() }} is reached without mounting
            the rows before it. Raise <code>prependPx</code> and
            <code>innerOffsetTop</code> grows, so the target moves by the same
            amount. Raise <code>stickyPx</code> and the row lands that far below
            the top edge.
          </p>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.anatomy__band {
  display: flex;
  align-items: center;
  padding-inline: var(--r-space-3);
  font-size: var(--r-font-size-xs);
  background-color: var(--r-color-bg);
  --band: color-mix(
    in srgb,
    var(--r-color-info) 25%,
    var(--r-color-bg-elevated)
  );
  background-image: linear-gradient(var(--band), var(--band));
  border-bottom: 1px solid var(--r-color-border-strong);
}
.anatomy__band--sticky {
  --band: color-mix(
    in srgb,
    var(--r-color-warning) 30%,
    var(--r-color-bg-elevated)
  );
}
.anatomy__field {
  display: inline-flex;
  align-items: center;
  gap: var(--r-space-2);
  font-size: var(--r-font-size-xs);
}
.anatomy__field input[type="number"] {
  width: 96px;
}

.anatomy__stage {
  display: grid;
  grid-template-columns: minmax(260px, 340px) auto minmax(0, 1fr);
  gap: var(--r-space-4);
  align-items: start;
}
.anatomy__stage:not(:has(.anatomy__map)) {
  grid-template-columns: minmax(260px, 340px) minmax(0, 1fr);
}

.anatomy__frame {
  position: relative;
  overflow: hidden;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-md);
}

.anatomy__inset {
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

.anatomy__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 100%;
  padding-inline: var(--r-space-3);
  border-bottom: 1px solid var(--r-color-border);
  background: var(--r-color-bg-elevated);
  font-size: var(--r-font-size-xs);
  font-variant-numeric: tabular-nums;
}
.anatomy__row-size {
  opacity: 0.6;
}
/* One hue, darker for closer to the viewport: the same ramp as the readout. */
.anatomy__row--in {
  background: v-bind("LOOK.in.background");
}
.anatomy__row--over {
  background: v-bind("LOOK.over.background");
}

/* X-ray: rows keep to the left, so the spacer behind them shows on the right,
   with each line's own transform written beside it. */
.anatomy--xray :deep(.r-virtual-scroller__inner) {
  background: v-bind("LOOK.spacer.background");
  outline: v-bind("LOOK.spacer.outline");
  outline-offset: v-bind("LOOK.spacer.outlineOffset");
}
.anatomy--xray :deep(.r-virtual-scroller__item) {
  right: 46%;
  outline: v-bind("LOOK.line.outline");
  outline-offset: v-bind("LOOK.line.outlineOffset");
}
.anatomy--xray :deep(.r-virtual-scroller__item)::after {
  content: attr(style);
  position: absolute;
  top: 50%;
  left: calc(100% + 8px);
  translate: 0 -50%;
  white-space: nowrap;
  font:
    10px/1 ui-monospace,
    monospace;
  opacity: 0.85;
  pointer-events: none;
}

.anatomy__map {
  position: relative;
  width: 36px;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
  background: var(--r-color-panel);
  overflow: hidden;
}
.anatomy__tick {
  position: absolute;
  left: 4px;
  right: 4px;
  background: var(--r-color-border-strong);
  opacity: 0.5;
}
.anatomy__tick--on {
  background: color-mix(
    in srgb,
    var(--r-color-brand-primary) 62%,
    var(--r-color-panel)
  );
  opacity: 1;
}
.anatomy__zone {
  position: absolute;
  left: 0;
  right: 0;
  pointer-events: none;
}
.anatomy__zone--mounted {
  background: color-mix(in srgb, var(--r-color-brand-primary) 22%, transparent);
  border-block: 1px solid var(--r-color-brand-primary);
}
.anatomy__zone--viewport {
  background: color-mix(in srgb, var(--r-color-brand-primary) 45%, transparent);
  border: 2px solid var(--r-color-brand-primary);
}

.anatomy__side {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  min-width: 0;
}
/* Name and value rows, ruled like the readout's table. */
.anatomy__stats {
  margin: 0;
  border-top: 1px solid var(--r-color-border);
  font-size: var(--r-font-size-xs);
}
.anatomy__stats > div {
  display: flex;
  justify-content: space-between;
  gap: var(--r-space-3);
  padding-block: var(--r-space-2);
  border-bottom: 1px solid var(--r-color-border);
}
.anatomy__stats dt {
  color: var(--r-color-fg-muted);
}
.anatomy__stats dd {
  margin: 0;
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.anatomy__stat--hot dd {
  font-weight: var(--r-font-weight-semibold);
}

.anatomy__legend,
.anatomy__note {
  margin: 0;
  font-size: var(--r-font-size-xs);
  opacity: 0.8;
}

.anatomy__panel {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  padding: var(--r-space-3);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
}
.anatomy__panel h4 {
  margin: 0;
  font-size: var(--r-font-size-sm);
}
.anatomy__jumps {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}

.anatomy__table {
  border-collapse: collapse;
  font:
    11px/1.5 ui-monospace,
    monospace;
}
.anatomy__table th,
.anatomy__table td {
  padding: 2px var(--r-space-2);
  text-align: right;
  border-bottom: 1px solid var(--r-color-border);
}
.anatomy__table td:last-child {
  text-align: left;
}
.anatomy__hit {
  background: color-mix(in srgb, var(--r-color-success) 25%, transparent);
}
</style>
