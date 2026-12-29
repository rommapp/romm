<script setup lang="ts">
// MetricMenuButton: picker for a per-user numeric metric on a ROM.
// Powers all three score controls in the GameActions ribbon: rating,
// difficulty (kind='rating'), and completion (kind='percent').
//
// Trigger: glass pill matching .r-game-btn--surface so it sits in
// the action row without visual breaks. The popup body is a shared
// MetricSection (also used by the mobile status sheet). Picking a
// rating closes the popup; the slider commits on drag-end and keeps
// the popup open.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import MetricSection from "@/app/components/GameActions/MetricSection.vue";
import { RIcon, RMenu, RTooltip } from "@/lib";

defineOptions({ inheritAttrs: false });

interface Props {
  kind?: "rating" | "percent";
  value: number;
  max?: number;
  step?: number;
  label: string;
  iconFull: string;
  iconEmpty: string;
  accent: string;
  disabled?: boolean;
  size?: "default" | "large";
}

const props = withDefaults(defineProps<Props>(), {
  kind: "rating",
  max: 10,
  step: 5,
  disabled: false,
  size: "large",
});

const emit = defineEmits<{
  (e: "update:value", v: number): void;
}>();

const { t } = useI18n();
const open = ref(false);

const valueLabel = computed(() => {
  if (props.value <= 0) return "—";
  return props.kind === "percent" ? `${props.value}%` : `${props.value}`;
});
</script>

<template>
  <RMenu
    v-model="open"
    :offset="8"
    :close-on-content-click="false"
    :width="kind === 'percent' ? '300px' : 'auto'"
  >
    <template #activator="{ props: activatorProps }">
      <button
        v-bind="activatorProps"
        type="button"
        class="r-metric-btn"
        :class="[
          `r-metric-btn--${size}`,
          { 'r-metric-btn--has-value': value > 0 },
        ]"
        :style="{ '--metric-accent': `var(--r-color-${accent})` }"
        :disabled="disabled"
        :aria-label="`${label}: ${value > 0 ? valueLabel : t('common.unset')}`"
      >
        <RIcon :icon="value > 0 ? iconFull : iconEmpty" />
        <span class="r-metric-btn__value">{{ valueLabel }}</span>
        <RTooltip activator="parent" :text="label" location="top" />
      </button>
    </template>

    <MetricSection
      :kind="kind"
      :value="value"
      :max="max"
      :step="step"
      :label="label"
      :icon-full="iconFull"
      :icon-empty="iconEmpty"
      :accent="accent"
      @update:value="(v) => emit('update:value', v)"
      @close="open = false"
    />
  </RMenu>
</template>

<style scoped>
/* Trigger: parallels .r-game-btn--surface so it sits in the
   action row without visual breaks. Translucent grey RTag-style
   surface, not the dark cover-overlay scrim. */
.r-metric-btn {
  appearance: none;
  border: 1px solid var(--r-color-border-strong);
  background: var(--r-color-surface);
  color: var(--r-color-fg-secondary);
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 44px;
  padding: 0 16px;
  border-radius: var(--r-radius-pill);
  cursor: pointer;
  font-family: inherit;
  font-weight: var(--r-font-weight-semibold);
  font-size: 14px;
  backdrop-filter: blur(20px);
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out),
    border-color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-metric-btn :deep(.mdi) {
  font-size: 20px;
}
.r-metric-btn--default {
  height: 40px;
  padding: 0 14px;
  font-size: 13px;
}
.r-metric-btn--default :deep(.mdi) {
  font-size: 20px;
}
.r-metric-btn:hover:not(:disabled) {
  background: var(--r-color-surface-hover);
  color: var(--r-color-fg);
}
.r-metric-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.r-metric-btn--has-value {
  color: var(--metric-accent);
}
.r-metric-btn--has-value:hover:not(:disabled) {
  color: var(--metric-accent);
}
.r-metric-btn__value {
  font-variant-numeric: tabular-nums;
  min-width: 1ch;
  text-align: center;
}
</style>
