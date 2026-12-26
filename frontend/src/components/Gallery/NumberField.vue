<script setup lang="ts">
// NumberField: one end of a numeric range. Emits only a number within bounds
// or null, and shows the applied number again when left with anything else.
import { ref, watch } from "vue";
import { RIcon, RTextField } from "@/lib";

defineOptions({ inheritAttrs: false });

interface Props {
  modelValue: number | null;
  label: string;
  icon: string;
  max: number;
  placeholder?: string | undefined;
}

const props = withDefaults(defineProps<Props>(), {
  placeholder: undefined,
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
  const value = Number(draft.value.replace(",", "."));
  if (value >= 0 && value <= props.max) emit("update:modelValue", value);
}
</script>

<template>
  <RTextField
    v-bind="$attrs"
    :model-value="draft"
    inputmode="decimal"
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
