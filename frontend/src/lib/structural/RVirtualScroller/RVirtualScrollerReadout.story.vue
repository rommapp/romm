<script setup lang="ts">
// Story-only readout shared by the scroller harnesses. One figure leads (how
// few rows are really mounted), one bar shows where the three ranges sit in
// the list to scale, and a plain table carries the rest. Every name is one the
// scroller's code uses.
import { computed } from "vue";
import type { ItemRange } from "./types";

interface Row {
  name: string;
  value: string;
}

const props = defineProps<{
  itemCount: number;
  /** Rows in the DOM, counted off the page. */
  mounted: number;
  /** The lines the scroller keeps mounted, as items. */
  rendered?: ItemRange | undefined;
  viewport: ItemRange;
  visible?: ItemRange | undefined;
  trail?: number[] | undefined;
  rows?: Row[];
}>();

const trailMarks = computed(() => {
  const total = Math.max(1, props.itemCount);
  return [...new Set(props.trail ?? [])].map((first) => (first / total) * 100);
});

type LayerKey = "rendered" | "viewport" | "visible";

const LAYERS: { key: LayerKey; name: string }[] = [
  { key: "rendered", name: "renderedRange" },
  { key: "viewport", name: "viewportRange" },
  { key: "visible", name: "visibleRange" },
];

const fmt = (n: number) => n.toLocaleString();
const isEmpty = (r: ItemRange | undefined) => !r || r.last < r.first;
const label = (r: ItemRange | undefined) =>
  !r || isEmpty(r) ? "none" : `${fmt(r.first)} to ${fmt(r.last)}`;

const layers = computed(() =>
  LAYERS.flatMap(({ key, name }) => {
    const range = props[key];
    if (range === undefined) return [];
    const total = Math.max(1, props.itemCount);
    return [
      {
        key,
        name,
        text: label(range),
        left: isEmpty(range) ? 0 : (range.first / total) * 100,
        width: isEmpty(range)
          ? 0
          : ((range.last - range.first + 1) / total) * 100,
      },
    ];
  }),
);

const share = computed(() => {
  if (props.itemCount === 0) return "0%";
  const pct = (props.mounted / props.itemCount) * 100;
  return pct < 0.1 ? "under 0.1%" : `${pct.toFixed(pct < 10 ? 1 : 0)}%`;
});

const summary = computed(
  () =>
    `Where the ranges sit in ${fmt(props.itemCount)} items: ` +
    layers.value.map((l) => `${l.name} ${l.text}`).join(", "),
);
</script>

<template>
  <section class="readout" aria-label="What the scroller is holding">
    <p class="readout__hero">
      <span class="readout__value">{{ fmt(mounted) }}</span>
      <span class="readout__caption">
        rows in the DOM, of {{ fmt(itemCount) }} items ({{ share }})
      </span>
    </p>

    <figure class="readout__chart">
      <div class="readout__track" role="img" :aria-label="summary">
        <i
          v-for="left in trailMarks"
          :key="left"
          class="readout__trail"
          data-trail
          :style="{ left: `${left}%` }"
        />
        <i
          v-for="layer in layers"
          :key="layer.key"
          class="readout__bar"
          :class="`readout__bar--${layer.key}`"
          :style="{ left: `${layer.left}%`, width: `${layer.width}%` }"
          :title="`${layer.name}: ${layer.text}`"
        />
      </div>
      <div class="readout__axis" aria-hidden="true">
        <span>0</span>
        <span>{{ fmt(itemCount) }} items</span>
      </div>
      <ul class="readout__legend">
        <li v-for="layer in layers" :key="layer.key">
          <span
            class="readout__swatch"
            :class="`readout__bar--${layer.key}`"
            aria-hidden="true"
          />
          <code>{{ layer.name }}</code>
          <span class="readout__range">{{ layer.text }}</span>
        </li>
        <li v-if="trail">
          <span
            class="readout__swatch readout__trail-swatch"
            aria-hidden="true"
          />
          <span>where the last skip passed</span>
          <span class="readout__range">{{ trailMarks.length }} stops</span>
        </li>
      </ul>
    </figure>

    <dl v-if="rows?.length" class="readout__rows">
      <div v-for="row in rows" :key="row.name">
        <dt>
          <code>{{ row.name }}</code>
        </dt>
        <dd>{{ row.value }}</dd>
      </div>
    </dl>
  </section>
</template>

<style scoped>
.readout {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-4);
  padding: var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-panel);
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg);
}

.readout__hero {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
  margin: 0;
}
.readout__value {
  font-size: 48px;
  line-height: 1;
  font-weight: var(--r-font-weight-semibold);
  letter-spacing: -0.02em;
}
.readout__caption {
  color: var(--r-color-fg-muted);
}

.readout__chart {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  margin: 0;
}
.readout__track {
  position: relative;
  height: 12px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--r-color-fg) 8%, var(--r-color-panel));
}
/* Nested ranges: each darker step sits inside the lighter one, set off by a
   2px gap of the surface colour. */
.readout__bar {
  position: absolute;
  top: 0;
  bottom: 0;
  min-width: 3px;
  border-radius: 4px;
}
.readout__bar--rendered {
  background: color-mix(
    in srgb,
    var(--r-color-brand-primary) 30%,
    var(--r-color-panel)
  );
}
.readout__bar--viewport {
  background: color-mix(
    in srgb,
    var(--r-color-brand-primary) 62%,
    var(--r-color-panel)
  );
  box-shadow: 0 0 0 2px var(--r-color-panel);
}
.readout__bar--visible {
  background: var(--r-color-brand-primary);
  box-shadow: 0 0 0 2px var(--r-color-panel);
}
.readout__trail {
  position: absolute;
  top: -5px;
  bottom: -5px;
  width: 2px;
  margin-left: -1px;
  background: var(--r-color-warning);
}
.readout__trail-swatch {
  background: var(--r-color-warning);
}
.readout__axis {
  display: flex;
  justify-content: space-between;
  color: var(--r-color-fg-faint);
  font-variant-numeric: tabular-nums;
}
.readout__legend {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
  margin: 0;
  padding: 0;
  list-style: none;
}
.readout__legend li {
  display: grid;
  grid-template-columns: 10px 1fr auto;
  align-items: center;
  gap: var(--r-space-2);
}
.readout__swatch {
  width: 10px;
  height: 10px;
  border-radius: 3px;
}
.readout__range {
  font-variant-numeric: tabular-nums;
}

.readout__rows {
  margin: 0;
  border-top: 1px solid var(--r-color-border);
}
.readout__rows > div {
  display: flex;
  justify-content: space-between;
  gap: var(--r-space-3);
  padding-block: var(--r-space-2);
  border-bottom: 1px solid var(--r-color-border);
}
.readout__rows dt {
  color: var(--r-color-fg-muted);
}
.readout__rows dd {
  margin: 0;
  text-align: right;
  font-variant-numeric: tabular-nums;
}

code {
  font-family: var(--r-font-family-mono, ui-monospace, monospace);
  font-size: inherit;
}
</style>
