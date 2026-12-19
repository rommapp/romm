<script setup lang="ts">
import { computed } from "vue";
import type { LineRange } from "../types";

const props = defineProps<{
  window: LineRange;
  kept: readonly number[];
  focus: string;
  keptColor: string;
}>();

const fmt = (n: number) => n.toLocaleString();

type Part =
  | { kind: "kept"; line: number }
  | { kind: "gap"; lines: number }
  | { kind: "window" };

const parts = computed<Part[]>(() => {
  const before = props.kept.filter((l) => l < props.window.first);
  const after = props.kept.filter((l) => l > props.window.last);
  const out: Part[] = [];
  for (const line of before) out.push({ kind: "kept", line });
  if (before.length) {
    out.push({ kind: "gap", lines: props.window.first - before.at(-1)! - 1 });
  }
  out.push({ kind: "window" });
  if (after.length) {
    out.push({ kind: "gap", lines: after[0]! - props.window.last - 1 });
  }
  for (const line of after) out.push({ kind: "kept", line });
  return out;
});

const caption = computed(() =>
  props.kept.length === 1
    ? "line kept outside the window"
    : "lines kept outside the window",
);
</script>

<template>
  <section class="kept" aria-label="Lines kept outside the window">
    <p class="kept__hero">
      <span class="kept__value">{{ fmt(kept.length) }}</span>
      <span class="kept__caption">{{ caption }}</span>
    </p>
    <p class="kept__note">
      Focus: {{ focus }}.
      <template v-if="!kept.length">
        Every line in the DOM is inside the window.
      </template>
    </p>
    <ol class="kept__map" aria-label="Lines in the DOM, in order, not to scale">
      <li
        v-for="(part, i) in parts"
        :key="i"
        class="kept__part"
        :class="`kept__part--${part.kind}`"
      >
        <template v-if="part.kind === 'kept'">
          kept: line {{ fmt(part.line) }}
        </template>
        <template v-else-if="part.kind === 'gap'">
          {{ fmt(part.lines) }} lines not in the DOM
        </template>
        <template v-else>
          the window: lines {{ fmt(window.first) }} to {{ fmt(window.last) }}
        </template>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.kept {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  padding: var(--r-space-3) var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
}

.kept__hero {
  display: flex;
  align-items: baseline;
  gap: var(--r-space-3);
  margin: 0;
}

.kept__value {
  font-size: 48px;
  font-weight: var(--r-font-weight-bold);
  line-height: 1;
}

.kept__caption,
.kept__note {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
}

.kept__map {
  display: flex;
  align-items: stretch;
  gap: var(--r-space-2);
  margin: var(--r-space-1) 0 0;
  padding: 0;
  list-style: none;
  font-size: var(--r-font-size-xs);
}

.kept__part {
  display: flex;
  align-items: center;
  padding: var(--r-space-2) var(--r-space-3);
  border-radius: var(--r-radius-sm);
}

.kept__part--kept {
  flex: none;
  background: color-mix(in srgb, v-bind(keptColor) 40%, var(--r-color-bg));
  box-shadow: inset 0 0 0 2px v-bind(keptColor);
  font-weight: var(--r-font-weight-semibold);
}

.kept__part--gap {
  flex: 1;
  justify-content: center;
  color: var(--r-color-fg-secondary);
  border-block: 1px solid var(--r-color-border);
}

.kept__part--window {
  flex: none;
  background: color-mix(in srgb, var(--r-color-fg) 14%, var(--r-color-bg));
}
</style>
