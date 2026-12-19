<script setup lang="ts">
import { computed } from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";

export interface TransportTrack {
  label: string;
  start: number;
  size: number;
}

const props = defineProps<{
  tracks: readonly TransportTrack[];
  current: number;
  position: number;
  canPrevious: boolean;
  canNext: boolean;
  previousLabel: string;
}>();

const emit = defineEmits<{
  previous: [];
  next: [];
  seek: [track: number];
}>();

const MAX_STRIP = 30;

const track = computed(() => props.tracks[props.current]);
const pad = (n: number) => String(n).padStart(2, "0");
const progress = computed(() =>
  track.value && track.value.size > 0
    ? Math.min(100, (props.position / track.value.size) * 100)
    : 0,
);
</script>

<template>
  <section class="transport" aria-label="Section transport">
    <div class="transport__display">
      <p class="transport__track">
        <span class="transport__number">{{
          track ? pad(current + 1) : "--"
        }}</span>
        <span class="transport__of">of {{ pad(tracks.length) }}</span>
      </p>
      <p class="transport__label">
        {{ track?.label ?? "Before the first section" }}
      </p>
      <p class="transport__position">
        {{
          track
            ? `item ${position.toLocaleString()} of ${track.size.toLocaleString()}`
            : "no section yet"
        }}
      </p>
      <div class="transport__bar" aria-hidden="true">
        <div class="transport__fill" :style="{ width: `${progress}%` }" />
      </div>
    </div>

    <ol v-if="tracks.length <= MAX_STRIP" class="transport__strip">
      <li v-for="(t, i) in tracks" :key="t.start">
        <button
          type="button"
          class="transport__cell"
          :aria-current="i === current ? 'true' : undefined"
          :aria-label="`Section ${i + 1}: ${t.label}`"
          :title="t.label"
          @click="emit('seek', i)"
        >
          {{ i + 1 }}
        </button>
      </li>
    </ol>

    <div class="transport__buttons">
      <RButton
        variant="outlined"
        :disabled="!canPrevious"
        :aria-label="previousLabel"
        @click="emit('previous')"
      >
        ⏮ {{ previousLabel }}
      </RButton>
      <RButton
        variant="outlined"
        :disabled="!canNext"
        aria-label="Next section"
        @click="emit('next')"
      >
        Next section ⏭
      </RButton>
    </div>
  </section>
</template>

<style scoped>
.transport {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  padding: var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  color: var(--r-color-fg);
}

.transport__display {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
}

.transport__display p {
  margin: 0;
}

.transport__track {
  display: flex;
  align-items: baseline;
  gap: var(--r-space-2);
}

.transport__number {
  font-size: 48px;
  font-weight: var(--r-font-weight-bold);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.transport__of {
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
}

.transport__label {
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
}

.transport__position {
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
  font-variant-numeric: tabular-nums;
}

.transport__bar {
  height: 6px;
  margin-top: var(--r-space-1);
  border-radius: 3px;
  background: color-mix(in srgb, var(--r-color-fg) 12%, transparent);
  overflow: hidden;
}

.transport__fill {
  height: 100%;
  border-radius: 3px;
  background: var(--r-color-brand-primary);
}

.transport__strip {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-1);
  margin: 0;
  padding: 0;
  list-style: none;
}

.transport__cell {
  min-width: 28px;
  height: 28px;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
  background: var(--r-color-bg);
  color: var(--r-color-fg);
  font: inherit;
  font-size: var(--r-font-size-xs);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.transport__cell[aria-current="true"] {
  border-color: var(--r-color-brand-primary);
  background: var(--r-color-brand-primary);
  color: var(--r-color-bg);
  font-weight: var(--r-font-weight-bold);
}

.transport__cell:focus-visible {
  outline: calc(var(--r-focus-ring-width) * 2) solid var(--r-color-fg);
  outline-offset: 2px;
}

.transport__buttons {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}
</style>
