<script setup lang="ts">
import { ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { UserIdentitySchema } from "@/__generated__";
import HashChip from "@/components/shared/HashChip.vue";
import { useConfirm } from "@/composables/useConfirm";
import { useFetchState } from "@/composables/useFetchState";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  RChip,
  RDropzone,
  REmptyState,
  RIcon,
  RSkeletonBlock,
} from "@/lib";
import identityApi from "@/services/api/platform-identity";
import type { Platform } from "@/stores/platforms";
import { formatBytes } from "@/utils";
import { errorMessage } from "@/utils/errorMessage";

const props = defineProps<{
  platform: Platform;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();

const {
  state: identity,
  isLoading,
  error,
  execute: fetchIdentity,
} = useFetchState(
  (platformId: number) => identityApi.getIdentity(platformId),
  null as UserIdentitySchema | null,
  { immediate: false },
);

watch(
  () => props.platform.id,
  (platformId) => {
    identity.value = null;
    void fetchIdentity(platformId);
  },
  { immediate: true },
);

const dropzone = ref<InstanceType<typeof RDropzone> | null>(null);
const busy = ref(false);

async function upload(files: File[]) {
  const file = files[0];
  const platformId = props.platform.id;
  if (!file || busy.value) return;
  if (
    identity.value &&
    !(await confirm({
      title: t("platform.identity-replace"),
      body: t("platform.identity-replace-confirm", {
        fileName: identity.value.file_name,
      }),
      confirmText: t("platform.identity-replace"),
      tone: "warning",
    }))
  ) {
    return;
  }

  busy.value = true;
  try {
    const uploaded = await identityApi.uploadIdentity(platformId, file);
    if (props.platform.id === platformId) identity.value = uploaded;
    snackbar.success(t("platform.identity-upload-success"), {
      icon: "mdi-check-circle",
    });
  } catch (err) {
    snackbar.error(
      t("platform.identity-upload-failed", { error: errorMessage(err) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    busy.value = false;
  }
}

async function remove() {
  const current = identity.value;
  const platformId = props.platform.id;
  if (!current || busy.value) return;
  const confirmed = await confirm({
    title: t("platform.identity-delete-title"),
    body: t("platform.identity-delete-body", { fileName: current.file_name }),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!confirmed) return;

  busy.value = true;
  try {
    await identityApi.deleteIdentity(platformId);
    if (props.platform.id === platformId) identity.value = null;
    snackbar.success(t("platform.identity-delete-success"), {
      icon: "mdi-check-circle",
    });
  } catch (err) {
    snackbar.error(
      t("platform.identity-delete-failed", { error: errorMessage(err) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    busy.value = false;
  }
}

function download() {
  if (!identity.value) return;
  const anchor = document.createElement("a");
  anchor.href = identityApi.contentUrl(props.platform.id);
  anchor.download = identity.value.file_name;
  anchor.click();
}
</script>

<template>
  <div class="r-identity">
    <RSkeletonBlock v-if="isLoading && !identity" height="180px" />

    <REmptyState
      v-else-if="error"
      icon="mdi-alert-circle-outline"
      :title="t('platform.identity-load-failed')"
      :hint="errorMessage(error)"
    >
      <template #actions>
        <RButton
          variant="flat"
          color="primary"
          prepend-icon="mdi-refresh"
          @click="fetchIdentity(props.platform.id)"
        >
          {{ t("platform.identity-retry") }}
        </RButton>
      </template>
    </REmptyState>

    <RDropzone
      v-else-if="!identity"
      :title="t('platform.identity-upload')"
      :hint="t('platform.identity-dropzone-hint')"
      :active-title="t('common.dropzone-drag-over')"
      :input-label="t('platform.identity-upload')"
      :disabled="busy"
      @files="upload"
    />

    <RDropzone
      v-else
      ref="dropzone"
      overlay
      :disabled="busy"
      :release-label="t('common.dropzone-drag-over')"
      :input-label="t('platform.identity-upload')"
      @files="upload"
    >
      <section class="r-identity__card">
        <div class="r-identity__file">
          <RIcon icon="mdi-account-key-outline" size="28" color="primary" />
          <div class="r-identity__file-body">
            <span class="r-identity__filename">{{ identity.file_name }}</span>
            <div class="r-identity__chips">
              <RChip size="x-small" variant="translucent">
                {{ formatBytes(identity.file_size_bytes) }}
              </RChip>
              <HashChip label="MD5" :value="identity.content_hash" compact />
            </div>
          </div>
        </div>

        <div class="r-identity__actions">
          <RButton
            variant="text"
            prepend-icon="mdi-download"
            :disabled="busy"
            @click="download"
          >
            {{ t("common.download") }}
          </RButton>
          <RButton
            variant="text"
            prepend-icon="mdi-cloud-upload-outline"
            :disabled="busy"
            @click="dropzone?.open()"
          >
            {{ t("platform.identity-replace") }}
          </RButton>
          <RButton
            variant="text"
            color="danger"
            prepend-icon="mdi-delete-outline"
            :disabled="busy"
            @click="remove"
          >
            {{ t("common.delete") }}
          </RButton>
        </div>
      </section>
    </RDropzone>

    <p class="r-identity__privacy">
      <RIcon icon="mdi-lock-outline" size="14" />
      {{ t("platform.identity-private-hint") }}
    </p>
  </div>
</template>

<style scoped>
.r-identity {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-identity__card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-4);
  padding: var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
}

.r-identity__file {
  display: flex;
  align-items: center;
  gap: var(--r-space-3);
  min-width: 0;
}

.r-identity__file-body {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--r-space-2);
  min-width: 0;
}

.r-identity__filename {
  max-width: 100%;
  overflow: hidden;
  color: var(--r-color-fg);
  font-weight: var(--r-font-weight-medium);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-identity__chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-1);
}

.r-identity__actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--r-space-1);
  flex-shrink: 0;
}

.r-identity__privacy {
  display: flex;
  align-items: flex-start;
  gap: var(--r-space-2);
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
  line-height: var(--r-line-height-relaxed);
}

.r-identity__privacy .r-icon {
  flex-shrink: 0;
  margin-top: var(--r-space-1);
}

html[data-bp~="sm-and-down"] .r-identity__card {
  align-items: stretch;
  flex-direction: column;
}

html[data-bp~="sm-and-down"] .r-identity__actions {
  justify-content: flex-start;
}
</style>
