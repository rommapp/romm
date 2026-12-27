<script setup lang="ts">
import { onBeforeMount, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";
import AuthBackLink from "@/app/components/shared/AuthBackLink.vue";
import AuthCard from "@/app/components/shared/AuthCard.vue";
import PasswordField from "@/app/components/shared/PasswordField.vue";
import { useSnackbar } from "@/app/composables/useSnackbar";
import userApi from "@/app/services/api/user";
import storeUsers from "@/app/stores/users";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RForm, RTextField } from "@/lib";

const { t } = useI18n();
const snackbar = useSnackbar();
const route = useRoute();
const router = useRouter();
const usersStore = storeUsers();
const token = route.query.token as string;

const username = ref("");
const email = ref("");
const password = ref("");
const submitting = ref(false);
const formRef = ref<InstanceType<typeof RForm> | null>(null);

async function register() {
  const result = await formRef.value?.validate();
  if (!result?.valid) return;
  submitting.value = true;
  try {
    await userApi.registerUser(
      username.value,
      email.value,
      password.value,
      token,
    );
    snackbar.success(t("login.register-success"), {
      icon: "mdi-check-circle",
      timeout: 5000,
    });
    void router.push("/login");
  } catch (error: unknown) {
    snackbar.error(t("login.register-failed", { error: errorMessage(error) }), {
      icon: "mdi-close-circle",
      timeout: 5000,
    });
  } finally {
    submitting.value = false;
  }
}

// Redirect if no invite token is present.
onBeforeMount(() => {
  if (!token) void router.push("/");
});
</script>

<template>
  <AuthCard>
    <RForm ref="formRef" class="r-register__form" @submit="register">
      <RTextField
        v-model="username"
        :label="t('settings.username')"
        type="text"
        variant="underlined"
        prepend-inner-icon="mdi-account"
        :rules="usersStore.usernameRules"
        autocomplete="username"
        :disabled="submitting"
      />
      <RTextField
        v-model="email"
        :label="t('settings.email')"
        type="email"
        variant="underlined"
        prepend-inner-icon="mdi-email"
        :rules="usersStore.emailRules"
        autocomplete="email"
        :disabled="submitting"
      />
      <PasswordField
        v-model="password"
        :label="t('settings.password')"
        autocomplete="new-password"
        :rules="usersStore.passwordRules"
        :disabled="submitting"
      />
      <RButton
        type="submit"
        variant="flat"
        color="primary"
        block
        prepend-icon="mdi-account-check"
        :loading="submitting"
        :disabled="submitting || !username || !email || !password"
      >
        {{ t("common.create") }}
      </RButton>
    </RForm>

    <AuthBackLink />
  </AuthCard>
</template>

<style scoped>
.r-register__form {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}
</style>
