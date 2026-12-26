<script setup lang="ts">
import { useTimeoutFn } from "@vueuse/core";
import { computed, onBeforeUnmount, ref, useId } from "vue";
import { useI18n } from "vue-i18n";
import { applyThemeAccent, isAccentColor } from "@/app/utils/themePalette";
import { RTooltip } from "@/lib";
import { colorBrand, themeAccents } from "@/lib/tokens";

defineOptions({ inheritAttrs: false });

/** "#rrggbb", or an empty string for the default palette. */
const model = defineModel<string>({ required: true });
const { t } = useI18n();
const inputId = useId();

const presets = computed(() => [
  {
    value: "",
    color: colorBrand.primary,
    label: t("settings.theme-accent-default"),
  },
  ...Object.entries(themeAccents).map(([name, color]) => ({
    value: color.toLowerCase(),
    color,
    label: t(`settings.theme-accent-${name}`),
  })),
]);

const normalize = (accent: string) =>
  isAccentColor(accent) ? accent.toLowerCase() : "";
const toPickerColor = (accent: string) =>
  normalize(accent) || colorBrand.primary.toLowerCase();

// Set while a color is being picked but not saved yet.
const previewed = ref<string | null>(null);
const selected = computed(() => normalize(previewed.value ?? model.value));
const isCustom = computed(
  () => !presets.value.some(({ value }) => value === selected.value),
);

// A picker closed on its starting color leaves the setting as it was.
function pickedColor(event: Event): string {
  const { value } = event.target as HTMLInputElement;
  return value === toPickerColor(model.value) ? model.value : value;
}

function select(value: string) {
  cancelCommit();
  previewed.value = null;
  model.value = value;
  // Also clears a preview when the setting itself doesn't change.
  applyThemeAccent(value);
}

// Every model write is saved to the server, so dragging only previews.
function onPreview(event: Event) {
  previewed.value = pickedColor(event);
  applyThemeAccent(previewed.value);
}

// Safari fires "change" on every drag step, so wait for the color to settle.
let pendingColor = "";
const {
  start: scheduleCommit,
  stop: cancelCommit,
  isPending: commitPending,
} = useTimeoutFn(() => select(pendingColor), 300, { immediate: false });

function onCommit(event: Event) {
  pendingColor = pickedColor(event);
  scheduleCommit();
}

// Saves a color still waiting to settle, and drops an uncommitted preview.
onBeforeUnmount(() => select(commitPending.value ? pendingColor : model.value));
</script>

<template>
  <div
    v-bind="$attrs"
    class="theme-accent"
    role="group"
    :aria-label="t('settings.theme-accent')"
  >
    <span class="theme-accent__title">{{ t("settings.theme-accent") }}</span>
    <div class="theme-accent__options">
      <RTooltip
        v-for="preset in presets"
        :key="preset.value"
        :text="preset.label"
      >
        <template #activator="{ props: tipProps }">
          <button
            v-bind="tipProps"
            type="button"
            class="theme-accent__option theme-accent__option--preset"
            :class="{
              'theme-accent__option--active': selected === preset.value,
            }"
            :aria-label="preset.label"
            :aria-pressed="selected === preset.value"
            @click="select(preset.value)"
          >
            <span
              class="theme-accent__dot"
              :style="{ backgroundColor: preset.color }"
            />
          </button>
        </template>
      </RTooltip>
      <label
        :for="inputId"
        class="theme-accent__option"
        :class="{ 'theme-accent__option--active': isCustom }"
      >
        <span
          class="theme-accent__dot"
          :class="{ 'theme-accent__dot--empty': !isCustom }"
          :style="isCustom ? { backgroundColor: selected } : undefined"
        />
        {{ t("settings.theme-accent-custom") }}
        <input
          :id="inputId"
          type="color"
          class="theme-accent__input"
          :value="toPickerColor(selected)"
          @input="onPreview"
          @change="onCommit"
        />
      </label>
    </div>
  </div>
</template>

<style scoped>
.theme-accent {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  padding: 0 var(--r-space-4) var(--r-space-4);
}
.theme-accent__title {
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-medium);
}
.theme-accent__options {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}
.theme-accent__option {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--r-space-2);
  height: 36px;
  padding: 0 var(--r-space-3);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-pill);
  background: var(--r-color-surface);
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-medium);
  cursor: pointer;
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    border-color var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}
.theme-accent__option--preset {
  width: 36px;
  padding: 0;
}
.theme-accent__option:hover {
  background: var(--r-color-surface-hover);
  color: var(--r-color-fg);
}
.theme-accent__option--active {
  border-color: color-mix(
    in srgb,
    var(--r-color-brand-primary) 60%,
    transparent
  );
  background: color-mix(in srgb, var(--r-color-brand-primary) 14%, transparent);
  color: var(--r-color-brand-primary);
}
.theme-accent__dot {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: var(--r-radius-full);
}
.theme-accent__dot--empty {
  border: 2px dashed currentcolor;
}
/* Covers the pill so the browser anchors its color popup there. */
.theme-accent__input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
html[data-input="key"] .theme-accent__option:has(:focus-visible),
html[data-input="pad"] .theme-accent__option:has(:focus-visible) {
  outline: var(--r-focus-ring-width) solid var(--r-color-focus);
  outline-offset: var(--r-focus-ring-offset);
}
html[data-bp~="sm-and-down"] .theme-accent__option {
  height: var(--r-touch-target);
}
html[data-bp~="sm-and-down"] .theme-accent__option--preset {
  width: var(--r-touch-target);
}
</style>
