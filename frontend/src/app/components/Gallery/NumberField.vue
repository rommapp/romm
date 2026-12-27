<script setup lang="ts">
// NumberField: one end of a numeric range. Emptying it emits null. Text that
// doesn't parse to a number in range is ignored, and the applied number comes back on blur.
import { ref, watch } from "vue";
import { RIcon, RTextField } from "@/lib";

defineOptions({ inheritAttrs: false });

interface Props {
  modelValue: number | null;
  label: string;
  icon: string;
  max?: number;
  placeholder?: string | undefined;
  /** Reads the typed text; null or NaN while it isn't a usable number. */
  parse?: (raw: string) => number | null;
  inputmode?: "decimal" | "numeric";
  maxlength?: number | undefined;
}

const props = withDefaults(defineProps<Props>(), {
  max: Number.MAX_SAFE_INTEGER,
  placeholder: undefined,
  parse: (raw: string) => Number(raw.replace(",", ".")),
  inputmode: "decimal",
  maxlength: undefined,
});

const emit = defineEmits<{
  (e: "update:modelValue", value: number | null): void;
}>();

const draft = ref("");

function resetDraft() {
  draft.value = props.modelValue === null ? "" : String(props.modelValue);
}
watch(() => props.modelValue, resetDraft, { immediate: true });

function onInput(raw: string) {
  draft.value = raw.trim();
  if (draft.value === "") {
    emit("update:modelValue", null);
    return;
  }
  const value = props.parse(draft.value);
  if (value !== null && value >= 0 && value <= props.max) {
    emit("update:modelValue", value);
  }
}
</script>

<template>
  <RTextField
    v-bind="$attrs"
    :model-value="draft"
    :inputmode="inputmode"
    :maxlength="maxlength"
    hide-details
    prefix-label="stacked"
    :placeholder="placeholder"
    @update:model-value="onInput"
    @blur="resetDraft"
  >
    <template #prefix-label>
      <RIcon :icon="icon" size="14" />
      {{ label }}
    </template>
  </RTextField>
</template>
