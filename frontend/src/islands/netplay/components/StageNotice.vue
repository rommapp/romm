<script setup lang="ts">
// StageNotice: covers the picture while the game stands still, and says why.
import { RSpinner } from "@/lib";

withDefaults(
  defineProps<{
    title: string;
    hint?: string | undefined;
    busy?: boolean | undefined;
  }>(),
  { hint: undefined, busy: false },
);
</script>

<template>
  <div class="stage-notice">
    <div class="stage-notice__panel" role="status">
      <RSpinner v-if="busy" :size="28" aria-hidden="true" />
      <p class="stage-notice__title">{{ title }}</p>
      <p v-if="hint" class="stage-notice__hint">{{ hint }}</p>
      <div v-if="$slots.actions" class="stage-notice__actions">
        <slot name="actions" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.stage-notice {
  position: absolute;
  inset: 0;
  z-index: 1;
  display: grid;
  place-items: center;
  padding: 16px;
  background: color-mix(in srgb, var(--r-color-canvas-bg) 65%, transparent);
}
.stage-notice__panel {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  max-width: 420px;
  padding: 24px;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  background: var(--r-color-bg-elevated);
  text-align: center;
}
.stage-notice__title,
.stage-notice__hint {
  margin: 0;
}
.stage-notice__title {
  color: var(--r-color-fg);
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
}
.stage-notice__hint {
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
}
.stage-notice__actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
.stage-notice__actions:empty {
  display: none;
}
</style>
