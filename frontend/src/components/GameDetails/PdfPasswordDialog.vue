<script setup lang="ts">
// PdfPasswordDialog: asks for the password of a protected PDF, and stays open
// while the PdfViewer tries it.
import { ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { RButton, RDialog, RForm, RTextField } from "@/lib";

const props = defineProps<{
  modelValue: boolean;
  /** True when the last password did not open the document. */
  wrong: boolean;
  busy: boolean;
}>();

const emit = defineEmits<{
  "update:modelValue": [open: boolean];
  submit: [password: string];
}>();

const { t } = useI18n();
const password = ref("");

watch(
  () => props.modelValue,
  () => {
    password.value = "";
  },
);

function submit() {
  if (password.value && !props.busy) emit("submit", password.value);
}
</script>

<template>
  <RDialog
    :model-value="modelValue"
    icon="mdi-lock-outline"
    :width="420"
    cancelable
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header>
      <span>{{ t("rom.pdf-password-needed") }}</span>
    </template>

    <template #content>
      <RForm @submit="submit">
        <!-- eslint-disable vuejs-accessibility/no-autofocus -- autofocusing the only field on dialog open is intentional modal UX -->
        <RTextField
          v-model="password"
          type="password"
          name="pdf-password"
          autocomplete="off"
          :label="t('login.password')"
          prefix-label="stacked"
          :error-messages="wrong ? t('rom.pdf-password-wrong') : undefined"
          autofocus
        />
        <!-- eslint-enable vuejs-accessibility/no-autofocus -->
      </RForm>
    </template>

    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-lock-open-variant-outline"
        :loading="busy"
        :disabled="!password"
        @click="submit"
      >
        {{ t("rom.unlock") }}
      </RButton>
    </template>
  </RDialog>
</template>
