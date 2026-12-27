<script setup lang="ts">
// The signed-in user's app data. Console identities get their own list, keyed
// by platform slug, because every emulator for that console reads the same file.
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { AppDataEntrySchema } from "@/__generated__";
import AppDataUploadDialog from "@/app/components/Settings/AppDataUploadDialog.vue";
import SettingsSection from "@/app/components/Settings/SettingsSection.vue";
import { useConfirm } from "@/app/composables/useConfirm";
import { useFetchState } from "@/app/composables/useFetchState";
import { useSnackbar } from "@/app/composables/useSnackbar";
import appDataApi, { IDENTITY_NAMESPACE } from "@/app/services/api/appdata";
import storeAuth from "@/app/stores/auth";
import storePlatforms from "@/app/stores/platforms";
import { formatBytes, formatRelativeDate } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import {
  RButton,
  REmptyState,
  RList,
  RListItem,
  RSkeletonBlock,
  RTag,
} from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const auth = storeAuth();
const platforms = storePlatforms();
const canWrite = computed(() => auth.scopes.includes("me.write"));

const {
  state: usage,
  isLoading,
  error,
  execute: refetch,
} = useFetchState(
  () => appDataApi.fetchAppData().then(({ data }) => data),
  null,
);

onMounted(() => void platforms.fetchPlatforms());

const groups = computed(() => {
  const entries = usage.value?.entries ?? [];
  return [
    {
      id: "identities",
      identity: true,
      title: t("settings.appdata-identities"),
      hint: t("settings.appdata-identities-description"),
      empty: t("settings.appdata-identities-empty"),
      emptyIcon: "mdi-card-account-details-outline",
      addLabel: t("settings.appdata-identity-add"),
      addIcon: "mdi-plus",
      entries: entries.filter((e) => e.namespace === IDENTITY_NAMESPACE),
    },
    {
      id: "others",
      identity: false,
      title: t("settings.appdata-other"),
      hint: null,
      empty: t("settings.appdata-empty"),
      emptyIcon: "mdi-database-off-outline",
      addLabel: t("common.upload"),
      addIcon: "mdi-upload",
      entries: entries.filter((e) => e.namespace !== IDENTITY_NAMESPACE),
    },
  ];
});

function label(entry: AppDataEntrySchema): string {
  if (entry.namespace === IDENTITY_NAMESPACE) {
    const platform = platforms.allPlatforms.find((p) => p.slug === entry.key);
    if (platform) return platform.display_name;
  }
  return `${entry.namespace} / ${entry.key}`;
}

function details(entry: AppDataEntrySchema): string {
  return `${formatBytes(entry.size_bytes, 1)} · ${formatRelativeDate(entry.updated_at)}`;
}

const uploadOpen = ref(false);
const uploadIdentity = ref(false);
function openUpload(identity: boolean) {
  uploadIdentity.value = identity;
  uploadOpen.value = true;
}

async function download(entry: AppDataEntrySchema) {
  try {
    const { data } = await appDataApi.fetchAppDataValue(
      entry.namespace,
      entry.key,
    );
    const url = URL.createObjectURL(data);
    const link = document.createElement("a");
    link.href = url;
    link.download = entry.key;
    link.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    snackbar.error(
      t("settings.appdata-download-failed", { detail: errorMessage(err) }),
    );
  }
}

const replaceInput = ref<HTMLInputElement | null>(null);
const replaceTarget = ref<AppDataEntrySchema | null>(null);
function chooseReplacement(entry: AppDataEntrySchema) {
  replaceTarget.value = entry;
  replaceInput.value?.click();
}

async function replace(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  const entry = replaceTarget.value;
  input.value = "";
  if (!file || !entry || !usage.value) return;
  const max = usage.value.max_value_bytes;
  if (file.size > max) {
    snackbar.error(
      t("settings.appdata-file-too-large", { max: formatBytes(max, 0) }),
    );
    return;
  }
  try {
    await appDataApi.putAppData(entry.namespace, entry.key, file);
    await refetch();
  } catch (err) {
    snackbar.error(
      t("settings.appdata-upload-failed", { detail: errorMessage(err) }),
    );
  }
}

async function remove(entry: AppDataEntrySchema) {
  const ok = await confirm({
    title: t("settings.appdata-delete-title"),
    body: t("settings.appdata-delete-body", { name: label(entry) }),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  try {
    await appDataApi.deleteAppData(entry.namespace, entry.key);
    await refetch();
  } catch (err) {
    snackbar.error(
      t("settings.appdata-delete-failed", { detail: errorMessage(err) }),
    );
  }
}
</script>

<template>
  <SettingsSection :title="t('settings.appdata')" icon="mdi-database-outline">
    <template v-if="usage" #header-actions>
      <RTag size="small" tone="neutral" class="r-appdata__usage">
        {{
          t("settings.appdata-usage", {
            used: formatBytes(usage.used_bytes, 1),
            max: formatBytes(usage.max_bytes, 0),
          })
        }}
      </RTag>
    </template>

    <p class="r-appdata__intro">{{ t("settings.appdata-description") }}</p>

    <div v-if="isLoading && !usage" class="r-appdata__body">
      <RSkeletonBlock height="40px" />
    </div>
    <div v-else-if="error" class="r-appdata__body r-appdata__error">
      <span>{{ t("settings.appdata-load-failed") }}</span>
      <RButton variant="text" size="small" @click="refetch()">
        {{ t("common.try-again") }}
      </RButton>
    </div>
    <template v-else-if="usage">
      <div
        v-for="group in groups"
        :key="group.id"
        class="r-appdata__group"
        :data-testid="`appdata-${group.id}`"
      >
        <div class="r-appdata__group-head">
          <div class="r-appdata__group-text">
            <h3 class="r-appdata__group-title">{{ group.title }}</h3>
            <p v-if="group.hint" class="r-appdata__group-hint">
              {{ group.hint }}
            </p>
          </div>
          <RButton
            v-if="canWrite"
            variant="outlined"
            size="small"
            :prepend-icon="group.addIcon"
            @click="openUpload(group.identity)"
          >
            {{ group.addLabel }}
          </RButton>
        </div>
        <REmptyState
          v-if="group.entries.length === 0"
          :icon="group.emptyIcon"
          :title="group.empty"
          size="small"
          variant="plain"
        />
        <RList v-else density="compact" class="r-appdata__list">
          <RListItem
            v-for="entry in group.entries"
            :key="`${entry.namespace}/${entry.key}`"
            :title="label(entry)"
            :subtitle="details(entry)"
          >
            <template #append>
              <div class="r-appdata__actions">
                <RButton
                  variant="text"
                  size="small"
                  icon="mdi-download"
                  :aria-label="t('common.download')"
                  :title="t('common.download')"
                  @click="download(entry)"
                />
                <template v-if="canWrite">
                  <RButton
                    variant="text"
                    size="small"
                    icon="mdi-file-replace-outline"
                    :aria-label="t('settings.appdata-replace')"
                    :title="t('settings.appdata-replace')"
                    @click="chooseReplacement(entry)"
                  />
                  <RButton
                    variant="text"
                    size="small"
                    icon="mdi-trash-can-outline"
                    color="danger"
                    :aria-label="t('common.delete')"
                    :title="t('common.delete')"
                    @click="remove(entry)"
                  />
                </template>
              </div>
            </template>
          </RListItem>
        </RList>
      </div>
    </template>

    <input
      ref="replaceInput"
      type="file"
      class="r-appdata__file"
      tabindex="-1"
      aria-hidden="true"
      @change="replace"
    />
    <AppDataUploadDialog
      v-if="usage"
      v-model="uploadOpen"
      :identity="uploadIdentity"
      :max-value-bytes="usage.max_value_bytes"
      :existing-keys="usage.entries.map((e) => `${e.namespace}/${e.key}`)"
      @saved="refetch()"
    />
  </SettingsSection>
</template>

<style scoped>
.r-appdata__intro {
  margin: 0;
  padding: 14px 16px;
  color: var(--r-color-fg-muted);
}

.r-appdata__body {
  padding: 14px 16px;
  border-top: 1px solid var(--r-color-border);
}

.r-appdata__error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-3);
  color: var(--r-color-fg-muted);
}

.r-appdata__group {
  border-top: 1px solid var(--r-color-border);
}

.r-appdata__group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-3);
  padding: 12px 16px 4px;
}

.r-appdata__group-text {
  min-width: 0;
}

.r-appdata__group-title {
  margin: 0;
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
}

.r-appdata__group-hint {
  margin: 2px 0 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-appdata__list {
  padding: 2px 8px 8px;
}

.r-appdata__actions {
  display: flex;
  gap: var(--r-space-1);
}

.r-appdata__file {
  display: none;
}
</style>
