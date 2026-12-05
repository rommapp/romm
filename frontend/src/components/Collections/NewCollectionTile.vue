<script setup lang="ts">
import { useI18n } from "vue-i18n";
import { RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

defineEmits<{
  (e: "create"): void;
}>();

const { t } = useI18n();
</script>

<template>
  <button
    type="button"
    class="new-collection-tile coll-tile"
    data-focus-key="collection-create"
    :aria-label="t('collection.create-collection')"
    @click="$emit('create')"
  >
    <span class="new-collection-tile__cover">
      <RIcon icon="mdi-plus" size="34" />
    </span>
    <span class="new-collection-tile__name">
      {{ t("collection.create-collection") }}
    </span>
  </button>
</template>

<style scoped>
.new-collection-tile {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.new-collection-tile__cover {
  display: grid;
  place-items: center;
  aspect-ratio: 140 / 188;
  border: 2px dashed var(--r-color-brand-primary);
  border-radius: var(--r-radius-lg);
  background: color-mix(in srgb, var(--r-color-brand-primary) 8%, transparent);
  color: var(--r-color-brand-primary);
  transition:
    background var(--r-motion-fast),
    box-shadow var(--r-motion-fast),
    transform var(--r-motion-fast);
}

html:not([data-input="pad"])
  .new-collection-tile:hover
  .new-collection-tile__cover,
.new-collection-tile:focus-visible .new-collection-tile__cover {
  background: color-mix(in srgb, var(--r-color-brand-primary) 16%, transparent);
  box-shadow:
    0 0 0 2px var(--r-color-brand-primary),
    0 0 18px color-mix(in srgb, var(--r-color-brand-primary) 45%, transparent);
  transform: scale(1.03);
}

.new-collection-tile:focus-visible {
  outline: none;
}

.new-collection-tile__name {
  overflow: hidden;
  color: var(--r-color-fg);
  font-weight: var(--r-font-weight-semibold);
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
