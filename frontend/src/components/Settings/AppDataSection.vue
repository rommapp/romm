<script setup lang="ts">
// AppDataSection: the values third-party apps stored for the signed-in user.
// The contents are opaque to RomM, so the only action is deleting one.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { AppDataEntrySchema } from "@/__generated__";
import SettingsSection from "@/components/Settings/SettingsSection.vue";
import { useConfirm } from "@/composables/useConfirm";
import { useFetchState } from "@/composables/useFetchState";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  REmptyState,
  RList,
  RListItem,
  RSkeletonBlock,
  RTag,
} from "@/lib";
import appDataApi from "@/services/api/appdata";
import storeAuth from "@/stores/auth";
import { formatBytes, formatRelativeDate } from "@/utils";
import { errorMessage } from "@/utils/errorMessage";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const auth = storeAuth();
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

const entries = computed(() => usage.value?.entries ?? []);

function label(entry: AppDataEntrySchema): string {
  return `${entry.namespace} / ${entry.key}`;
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
    <REmptyState
      v-else-if="entries.length === 0"
      icon="mdi-database-off-outline"
      :title="t('settings.appdata-empty')"
      size="small"
      variant="plain"
      class="r-appdata__body"
    />
    <RList v-else density="compact" class="r-appdata__list">
      <RListItem
        v-for="entry in entries"
        :key="`${entry.namespace}/${entry.key}`"
        :title="label(entry)"
        :subtitle="`${formatBytes(entry.size_bytes, 1)} · ${formatRelativeDate(entry.updated_at)}`"
      >
        <template v-if="canWrite" #append>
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
      </RListItem>
    </RList>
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

.r-appdata__list {
  padding: 6px 8px;
  border-top: 1px solid var(--r-color-border);
}
</style>
