<script setup lang="ts">
export interface LegendEntry {
  label: string;
  swatch: Record<string, string>;
}

defineProps<{ entries: readonly LegendEntry[] }>();
</script>

<template>
  <ul v-if="entries.length" class="legend" aria-label="Legend">
    <li v-for="entry in entries" :key="entry.label" class="legend__entry">
      <i class="legend__swatch" :style="entry.swatch" aria-hidden="true" />
      {{ entry.label }}
    </li>
  </ul>
</template>

<style scoped>
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2) var(--r-space-4);
  margin: 0;
  padding: var(--r-space-2) var(--r-space-3);
  list-style: none;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  font-size: var(--r-font-size-xs);
}

.legend__entry {
  display: inline-flex;
  align-items: center;
  gap: var(--r-space-2);
}

.legend__swatch {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: var(--r-radius-sm);
  border: 1px solid var(--r-color-border-strong);
  background: var(--r-color-bg-elevated);
}
</style>
