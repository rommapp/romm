<script lang="ts">
export const COUNT_STEPS = 1000;
export const COUNT_MAX = 100_000;

const KNEE = 10;
const KNEE_SHARE = 0.25;

function niceCount(n: number): number {
  if (n < 100) return Math.round(n);
  const unit = 10 ** (Math.floor(Math.log10(n)) - 1);
  return Math.round(n / unit) * unit;
}

export function countAt(position: number, max = COUNT_MAX): number {
  const t = Math.min(1, Math.max(0, position / COUNT_STEPS));
  if (max <= KNEE) return Math.round(t * max);
  if (t <= KNEE_SHARE) return Math.round((t / KNEE_SHARE) * KNEE);
  const decades = (t - KNEE_SHARE) / (1 - KNEE_SHARE);
  return Math.min(max, niceCount(KNEE * (max / KNEE) ** decades));
}

export function positionOf(count: number, max = COUNT_MAX): number {
  const n = Math.min(max, Math.max(0, count));
  const t =
    max <= KNEE
      ? n / Math.max(1, max)
      : n <= KNEE
        ? (n / KNEE) * KNEE_SHARE
        : KNEE_SHARE +
          (1 - KNEE_SHARE) * (Math.log(n / KNEE) / Math.log(max / KNEE));
  const near = Math.round(t * COUNT_STEPS);
  return [near, near - 1, near + 1]
    .filter((p) => p >= 0 && p <= COUNT_STEPS)
    .reduce((best, p) =>
      Math.abs(countAt(p, max) - n) < Math.abs(countAt(best, max) - n)
        ? p
        : best,
    );
}
</script>

<script setup lang="ts">
import { computed, useId } from "vue";

const props = withDefaults(defineProps<{ max?: number; label?: string }>(), {
  max: COUNT_MAX,
  label: "Items",
});

const count = defineModel<number>({ required: true });

const id = useId();
const TICKS = [0, 5, 10, 100, 1_000, 10_000, 100_000];

const position = computed({
  get: () => positionOf(count.value, props.max),
  set: (p: number) => {
    count.value = countAt(p, props.max);
  },
});

const ticks = computed(() =>
  TICKS.filter((n) => n <= props.max).map((n) => ({
    n,
    label: n >= 1000 ? `${n / 1000}k` : String(n),
    left: `${(positionOf(n, props.max) / COUNT_STEPS) * 100}%`,
  })),
);
</script>

<template>
  <div class="count">
    <label class="count__label" :for="id">
      <span class="count__head">
        <span>{{ label }}</span>
        <output :for="id" class="count__value">{{
          count.toLocaleString()
        }}</output>
      </span>
      <input
        :id="id"
        v-model.number="position"
        class="count__range"
        type="range"
        min="0"
        :max="COUNT_STEPS"
        step="1"
        :aria-valuetext="`${count.toLocaleString()} items`"
      />
    </label>
    <div class="count__ticks" aria-hidden="true">
      <span
        v-for="tick in ticks"
        :key="tick.n"
        class="count__tick"
        :style="{ left: tick.left }"
        >{{ tick.label }}</span
      >
    </div>
  </div>
</template>

<style scoped>
.count {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
  padding: var(--r-space-3);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  color: var(--r-color-fg);
  font-size: var(--r-font-size-sm);
}

.count__label {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
}

.count__head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
}

.count__value {
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
  font-variant-numeric: tabular-nums;
}

.count__range {
  width: 100%;
  margin: 0;
  accent-color: var(--r-color-brand-primary);
}

.count__ticks {
  position: relative;
  height: 1.2em;
  margin-inline: 8px;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-xs);
  font-variant-numeric: tabular-nums;
}

.count__tick {
  position: absolute;
  transform: translateX(-50%);
}
</style>
