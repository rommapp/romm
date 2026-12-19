<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    tileSize?: number;
  }>(),
  { tileSize: 36 },
);

defineEmits<{
  (e: "create"): void;
}>();

const { t } = useI18n();
const rowStyle = computed(() => ({
  "--tile-w": `${props.tileSize}px`,
}));
</script>

<template>
  <button
    type="button"
    class="new-row"
    :style="rowStyle"
    :aria-label="t('collection.create-collection')"
    @click="$emit('create')"
  >
    <span class="new-row__tile">
      <RIcon icon="mdi-plus" size="22" />
    </span>
    <span class="new-row__label">
      {{ t("collection.create-collection") }}
    </span>
  </button>
</template>

<style scoped>
.new-row {
  display: grid;
  grid-template-columns: var(--tile-w, 36px) 1fr;
  align-items: center;
  gap: 14px;
  width: 100%;
  margin: 0;
  padding: 10px 16px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--r-motion-fast) var(--r-motion-ease-out);
}

.new-row:hover {
  background: var(--r-color-bg-elevated);
}

.new-row__tile {
  display: grid;
  place-items: center;
  width: var(--tile-w, 36px);
  aspect-ratio: 140 / 188;
  border: 1px solid var(--r-color-brand-primary);
  border-radius: 6px;
  background: color-mix(in srgb, var(--r-color-brand-primary) 16%, transparent);
  color: var(--r-color-brand-primary);
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}

.new-row:hover .new-row__tile,
.new-row:focus-visible .new-row__tile {
  background: color-mix(in srgb, var(--r-color-brand-primary) 28%, transparent);
  color: var(--r-color-overlay-fg);
}

.new-row:focus-visible {
  outline: 2px solid var(--r-color-brand-primary);
  outline-offset: -2px;
}

.new-row__label {
  color: var(--r-color-brand-primary);
  font-weight: var(--r-font-weight-semibold);
}

.r-app.r-light .new-row:hover {
  background: color-mix(in srgb, var(--r-color-fg) 5%, transparent);
}
</style>
