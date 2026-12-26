<script setup lang="ts">
// ResetForm: username-only form that triggers a password-reset email.
// Emits `done` on success and `cancel` when the user backs out.
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import { useSnackbar } from "@/app/composables/useSnackbar";
import identityApi from "@/app/services/api/identity";
import storeHeartbeat from "@/app/stores/heartbeat";
import { RButton, RTextField } from "@/lib";

defineOptions({ inheritAttrs: false });

const emit = defineEmits<{
  (e: "done"): void;
  (e: "cancel"): void;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const heartbeat = storeHeartbeat();

const forgotUser = ref("");
const sending = ref(false);

async function submit() {
  if (!forgotUser.value) return;
  sending.value = true;
  try {
    await identityApi.requestPasswordReset(forgotUser.value);
    snackbar.success(
      t(
        heartbeat.value.NOTIFICATIONS.EMAILS_RESET_LINKS
          ? "login.reset-sent-email"
          : "login.reset-sent",
      ),
      { icon: "mdi-check-circle" },
    );
    forgotUser.value = "";
    emit("done");
  } catch (error) {
    console.error("Error sending reset link: ", error);
    snackbar.error(t("login.reset-link-failed"), { icon: "mdi-alert-circle" });
  } finally {
    sending.value = false;
  }
}
</script>

<template>
  <form class="r-reset-form" @submit.prevent="submit">
    <RTextField
      v-model="forgotUser"
      :label="t('login.username')"
      type="text"
      variant="underlined"
      prepend-inner-icon="mdi-account"
      :disabled="sending"
    />
    <RButton
      type="submit"
      variant="flat"
      color="primary"
      block
      prepend-icon="mdi-lock-reset"
      :loading="sending"
      :disabled="sending || !forgotUser"
    >
      {{ t("login.send-reset-link") }}
    </RButton>
    <RButton
      variant="outlined"
      block
      prepend-icon="mdi-chevron-left"
      @click="
        forgotUser = '';
        emit('cancel');
      "
    >
      {{ t("common.cancel") }}
    </RButton>
  </form>
</template>

<style scoped>
.r-reset-form {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}
</style>
