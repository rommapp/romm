<script setup lang="ts">
// PdfPasswordDialog: asks for the password of a protected PDF, and stays open
// while the RPdfViewer tries it.
import { ref, watch } from "vue";
import { useChromeLabels } from "@/lib/a11y/chromeLabels";
import { RForm } from "@/lib/forms/RForm";
import { RTextField } from "@/lib/forms/RTextField";
import { RDialog } from "@/lib/overlays/RDialog";
import { RButton } from "@/lib/primitives/RButton";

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

const labels = useChromeLabels();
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
      <span>{{ labels.passwordNeeded }}</span>
    </template>

    <template #content>
      <RForm @submit="submit">
        <!-- eslint-disable vuejs-accessibility/no-autofocus -- autofocusing the only field on dialog open is intentional modal UX -->
        <RTextField
          v-model="password"
          type="password"
          name="pdf-password"
          autocomplete="off"
          :label="labels.password"
          prefix-label="stacked"
          :error-messages="wrong ? labels.passwordWrong : undefined"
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
        {{ labels.unlock }}
      </RButton>
    </template>
  </RDialog>
</template>
