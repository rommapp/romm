<script setup lang="ts">
// YearField: one end of a year range. Emits only a complete year or null, so
// the gallery does not refetch for every digit typed.
import { ref, watch } from "vue";
import { RIcon, RTextField } from "@/lib";
import { parseYear } from "@/utils/releaseYears";

defineOptions({ inheritAttrs: false });

interface Props {
  modelValue: number | null;
  label: string;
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
  const year = parseYear(draft.value);
  if (year !== null || draft.value === "") emit("update:modelValue", year);
}
</script>

<template>
  <RTextField
    v-bind="$attrs"
    :model-value="draft"
    inputmode="numeric"
    :maxlength="4"
    hide-details
    prefix-label="stacked"
    :placeholder="placeholder"
    @update:model-value="onInput"
    @blur="resetDraft"
  >
    <template #prefix-label>
      <RIcon icon="mdi-calendar-outline" size="14" />
      {{ label }}
    </template>
  </RTextField>
</template>
