<script setup lang="ts">
// FieldLockButton: the padlock toggle that sits in or beside a lockable field.
import { useI18n } from "vue-i18n";
import { RButton } from "@/lib";

defineOptions({ inheritAttrs: false });

withDefaults(
  defineProps<{
    locked: boolean;
    disabled?: boolean;
    loading?: boolean;
    /** Outlined beside other outlined buttons, plain inside an input. */
    variant?: "text" | "outlined";
  }>(),
  { variant: "text" },
);

const emit = defineEmits<{ toggle: [] }>();

const { t } = useI18n();
</script>

<template>
  <RButton
    class="r-field-lock"
    :icon="locked ? 'mdi-lock' : 'mdi-lock-open-variant-outline'"
    :variant="variant"
    density="compact"
    size="small"
    :active="locked"
    :aria-label="t('rom.lock')"
    :tooltip="locked ? t('rom.field-locked') : t('rom.field-unlocked')"
    :disabled="disabled"
    :loading="loading"
    v-bind="$attrs"
    @click="emit('toggle')"
  />
</template>
