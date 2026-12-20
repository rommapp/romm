<script setup lang="ts">
// LockFieldToggles: one pressed/unpressed padlock button per lockable
// field. The edit dialog binds a ROM's lock set; the bulk dialog binds
// the fields it is about to lock or unlock.
import { useI18n } from "vue-i18n";
import type { LockableField } from "@/__generated__";
import { RButton } from "@/lib";

defineOptions({ inheritAttrs: false });

defineProps<{
  disabled?: boolean;
}>();

const model = defineModel<LockableField[]>({ required: true });

const { t } = useI18n();

const FIELDS: readonly { field: LockableField; labelKey: string }[] = [
  { field: "name", labelKey: "common.name" },
  { field: "summary", labelKey: "rom.summary" },
  { field: "url_cover", labelKey: "rom.cover" },
  { field: "url_screenshots", labelKey: "rom.screenshots" },
  { field: "url_manual", labelKey: "rom.manual" },
];

function toggle(field: LockableField) {
  model.value = model.value.includes(field)
    ? model.value.filter((f) => f !== field)
    : [...model.value, field];
}
</script>

<template>
  <div class="r-lock-toggles" role="group" v-bind="$attrs">
    <RButton
      v-for="{ field, labelKey } in FIELDS"
      :key="field"
      variant="outlined"
      density="compact"
      :active="model.includes(field)"
      :prepend-icon="
        model.includes(field) ? 'mdi-lock' : 'mdi-lock-open-variant-outline'
      "
      :disabled="disabled"
      @click="toggle(field)"
    >
      {{ t(labelKey) }}
    </RButton>
  </div>
</template>

<style scoped>
.r-lock-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}
</style>
