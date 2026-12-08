<script setup lang="ts">
// RetroAchievementsSection: links a RomM account to a RetroAchievements
// profile and triggers a re-sync. Linking sends the RA username and password
// once to the backend, which keeps only a sealed token for streamed games;
// the password is cleared after every attempt and never stored here. The
// linked state offers Sync and Unlink. Listens to `auth.user` so the
// connection chip stays accurate.
import axios from "axios";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import SettingsSection from "@/components/Settings/SettingsSection.vue";
import { useConfirm } from "@/composables/useConfirm";
import { useSnackbar } from "@/composables/useSnackbar";
import { useSocketEvent } from "@/composables/useSocketEvent";
import { RButton, RTag, RTextField } from "@/lib";
import userApi from "@/services/api/user";
import storeAuth from "@/stores/auth";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const auth = storeAuth();
const snackbar = useSnackbar();
const confirm = useConfirm();

const username = ref(auth.user?.ra_username ?? "");
const password = ref("");
const submitting = ref(false);
const unlinking = ref(false);
const syncing = ref(false);

watch(
  () => auth.user?.ra_username,
  (next) => {
    username.value = next ?? "";
  },
);

// The sync runs as a background job, so its outcome arrives over the socket.
useSocketEvent<{ ok: boolean }>("ra:synced", ({ ok }) => {
  void auth.fetchCurrentUser();
  if (!ok) {
    snackbar.error(t("settings.ra-sync-failed"), { icon: "mdi-close-circle" });
  }
});

const linkedUsername = computed(() => auth.user?.ra_username ?? "");
const hasUsername = computed(() => linkedUsername.value.length > 0);
const isLinked = computed(() => auth.user?.ra_login_stored === true);
const busy = computed(
  () => submitting.value || unlinking.value || syncing.value,
);
const canLink = computed(
  () => !busy.value && username.value.trim() !== "" && password.value !== "",
);

function linkErrorMessage(err: unknown): string {
  const status = axios.isAxiosError(err) ? err.response?.status : undefined;
  if (status === 400) return t("settings.ra-link-rejected");
  if (status === 429) return t("settings.ra-link-rate-limited");
  if (status === 504) return t("settings.ra-link-timeout");
  if (status === 502) return t("settings.ra-link-unreachable");
  return t("settings.ra-link-failed");
}

async function link() {
  if (!auth.user || !canLink.value) return;
  submitting.value = true;
  try {
    await userApi.linkRetroAchievements({
      id: auth.user.id,
      username: username.value.trim(),
      password: password.value,
    });
    password.value = "";
    await auth.fetchCurrentUser();
    snackbar.success(t("settings.ra-linked"), { icon: "mdi-check-bold" });
  } catch (err) {
    // Never log the error object: it carries the request body.
    snackbar.error(linkErrorMessage(err), { icon: "mdi-close-circle" });
    return;
  } finally {
    password.value = "";
    submitting.value = false;
  }
  // The backend resets progression on link and queues nothing, so start a
  // full sync. Best effort: the link already counts as done.
  try {
    await userApi.refreshRetroAchievements({
      id: auth.user.id,
      incremental: false,
    });
  } catch {
    snackbar.error(t("settings.ra-sync-failed"), { icon: "mdi-close-circle" });
  }
}

async function unlink() {
  if (!auth.user || busy.value) return;
  const ok = await confirm({
    title: t("settings.ra-unlink-title"),
    body: t("settings.ra-unlink-body"),
    confirmText: t("settings.ra-unlink"),
    tone: "danger",
  });
  if (!ok) return;
  unlinking.value = true;
  try {
    await userApi.unlinkRetroAchievements({ id: auth.user.id });
    await auth.fetchCurrentUser();
    snackbar.success(t("settings.ra-unlinked"), { icon: "mdi-check-bold" });
  } catch (err) {
    console.error(err);
    snackbar.error(t("settings.ra-unlink-failed"), {
      icon: "mdi-close-circle",
    });
  } finally {
    unlinking.value = false;
  }
}

async function sync() {
  if (!auth.user || busy.value) return;
  syncing.value = true;
  try {
    await userApi.refreshRetroAchievements({
      id: auth.user.id,
      incremental: true,
    });
    snackbar.success(t("settings.ra-sync-started"), {
      icon: "mdi-check-bold",
    });
  } catch (err) {
    console.error(err);
    snackbar.error(t("settings.ra-sync-failed"), { icon: "mdi-close-circle" });
  } finally {
    syncing.value = false;
  }
}
</script>

<template>
  <SettingsSection :title="t('settings.retroachievements')" icon="mdi-trophy">
    <template #header-actions>
      <RTag
        :prepend-icon="isLinked ? 'mdi-link-variant' : 'mdi-link-variant-off'"
        :tone="isLinked ? 'success' : 'neutral'"
        size="small"
      >
        {{
          isLinked
            ? t("settings.ra-connected", { username: `@${linkedUsername}` })
            : t("settings.ra-not-linked")
        }}
      </RTag>
    </template>
    <template v-if="!isLinked">
      <div class="r-ra__field">
        <RTextField
          v-model="username"
          prefix-label="stacked"
          hide-details
          autocomplete="username"
          :disabled="busy"
          @keyup.enter="link"
        >
          <template #prefix-label>{{ t("settings.username") }}</template>
        </RTextField>
      </div>
      <div class="r-ra__field">
        <RTextField
          v-model="password"
          type="password"
          prefix-label="stacked"
          hide-details
          autocomplete="current-password"
          :disabled="busy"
          @keyup.enter="link"
        >
          <template #prefix-label>{{ t("settings.password") }}</template>
        </RTextField>
      </div>
    </template>
    <p class="r-ra__note">{{ t("settings.ra-token-note") }}</p>
    <div class="r-ra__actions">
      <RButton
        v-if="!isLinked"
        variant="flat"
        color="primary"
        prepend-icon="mdi-link-variant"
        :loading="submitting"
        :disabled="!canLink"
        @click="link"
      >
        {{ t("settings.ra-link") }}
      </RButton>
      <RButton
        v-if="hasUsername"
        :variant="isLinked ? 'flat' : 'text'"
        :color="isLinked ? 'primary' : undefined"
        prepend-icon="mdi-sync"
        :loading="syncing"
        :disabled="busy"
        @click="sync"
      >
        {{ t("common.sync") }}
      </RButton>
      <RButton
        v-if="isLinked"
        variant="text"
        prepend-icon="mdi-link-variant-off"
        :loading="unlinking"
        :disabled="busy"
        @click="unlink"
      >
        {{ t("settings.ra-unlink") }}
      </RButton>
    </div>
  </SettingsSection>
</template>

<style scoped>
.r-ra__field {
  padding: 14px 16px;
}

.r-ra__note {
  margin: 0;
  padding: 0 16px 14px;
  font-size: 12px;
  color: var(--r-color-fg-muted);
}

.r-ra__actions {
  display: flex;
  gap: 10px;
  padding: 14px 16px;
  border-top: 1px solid var(--r-color-border);
}
</style>
