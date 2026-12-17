<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { UserIdentitySchema } from "@/__generated__";
import HashChip from "@/components/shared/HashChip.vue";
import { useCan } from "@/composables/useCan";
import { useConfirm } from "@/composables/useConfirm";
import { useFetchState } from "@/composables/useFetchState";
import { useIsAlive } from "@/composables/useIsAlive";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  RChip,
  RDropzone,
  REmptyState,
  RIcon,
  RSkeletonBlock,
} from "@/lib";
import userIdentityApi from "@/services/api/user-identity";
import type { Platform } from "@/stores/platforms";
import { formatBytes } from "@/utils";
import { errorMessage } from "@/utils/errorMessage";

const props = defineProps<{
  platform: Platform;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const isAlive = useIsAlive();
const canWrite = useCan("asset.edit");

const {
  state: identities,
  isLoading,
  error,
  execute: fetchIdentities,
} = useFetchState(
  async (platformId: number) => {
    const { data } = await userIdentityApi.getUserIdentities({ platformId });
    return data;
  },
  [] as UserIdentitySchema[],
  { immediate: false },
);

const identity = computed(() => identities.value[0] ?? null);
const identityDz = ref<InstanceType<typeof RDropzone> | null>(null);
const pendingFile = ref<File | null>(null);
const uploading = ref(false);
const deleting = ref(false);

watch(
  () => props.platform.id,
  (platformId) => {
    identities.value = [];
    pendingFile.value = null;
    void fetchIdentities(platformId);
  },
  { immediate: true },
);

function openUpload() {
  identityDz.value?.open();
}

function selectFile(files: File[]) {
  pendingFile.value = files[0] ?? null;
}

async function uploadIdentity() {
  const file = pendingFile.value;
  const current = identity.value;
  const platformId = props.platform.id;
  if (!file || uploading.value) return;

  if (current) {
    const confirmed = await confirm({
      title: t("platform.identity-replace"),
      body: t("platform.identity-replace-confirm", {
        fileName: current.file_name,
      }),
      confirmText: t("platform.identity-replace"),
      tone: "warning",
    });
    if (
      !confirmed ||
      pendingFile.value !== file ||
      props.platform.id !== platformId
    ) {
      return;
    }
  }

  uploading.value = true;
  try {
    const uploaded = await userIdentityApi.uploadUserIdentity({
      platformId,
      file,
    });
    if (!isAlive.value || props.platform.id !== platformId) return;
    identities.value = [uploaded];
    pendingFile.value = null;
    snackbar.success(t("platform.identity-upload-success"), {
      icon: "mdi-check-circle",
    });
  } catch (err) {
    snackbar.error(
      t("platform.identity-upload-failed", { error: errorMessage(err) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    uploading.value = false;
  }
}

function downloadIdentity() {
  const current = identity.value;
  if (!current) return;
  const anchor = document.createElement("a");
  anchor.href = `/api/user_identities/${current.id}/content/${encodeURIComponent(current.file_name)}`;
  anchor.download = current.file_name;
  anchor.click();
}

async function deleteIdentity() {
  const current = identity.value;
  const platformId = props.platform.id;
  if (!current || deleting.value) return;
  const confirmed = await confirm({
    title: t("platform.identity-delete-title"),
    body: t("platform.identity-delete-body", { fileName: current.file_name }),
    confirmText: t("common.delete"),
    tone: "danger",
    requireTyped: t("rom.delete-keyword"),
  });
  if (!confirmed || props.platform.id !== platformId) return;

  deleting.value = true;
  try {
    await userIdentityApi.deleteUserIdentity(current.id);
    if (!isAlive.value || props.platform.id !== platformId) return;
    identities.value = [];
    pendingFile.value = null;
    snackbar.success(t("platform.identity-delete-success"), {
      icon: "mdi-check-circle",
    });
  } catch (err) {
    snackbar.error(
      t("platform.identity-delete-failed", { error: errorMessage(err) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    deleting.value = false;
  }
}
</script>

<template>
  <div class="r-identity">
    <RSkeletonBlock v-if="isLoading && !identity" height="180px" />

    <REmptyState
      v-else-if="error && !identity"
      icon="mdi-alert-circle-outline"
      :title="t('platform.identity-load-failed')"
      :hint="errorMessage(error)"
    >
      <template #actions>
        <RButton
          variant="flat"
          color="primary"
          prepend-icon="mdi-refresh"
          @click="fetchIdentities(props.platform.id)"
        >
          {{ t("platform.identity-retry") }}
        </RButton>
      </template>
    </REmptyState>

    <RDropzone
      v-else-if="!identity && !pendingFile && canWrite"
      :title="t('platform.identity-upload')"
      :hint="t('platform.identity-dropzone-hint')"
      :active-title="t('common.dropzone-drag-over')"
      :input-label="t('platform.identity-upload')"
      @files="selectFile"
    />

    <RDropzone
      v-else-if="identity || pendingFile"
      ref="identityDz"
      overlay
      :disabled="!canWrite || uploading || deleting"
      :release-label="t('common.dropzone-drag-over')"
      :input-label="t('platform.identity-upload')"
      @files="selectFile"
    >
      <div class="r-identity__content">
        <section v-if="identity" class="r-identity__card">
          <div class="r-identity__file">
            <RIcon icon="mdi-account-key-outline" size="28" color="primary" />
            <div class="r-identity__file-body">
              <span class="r-identity__filename">{{ identity.file_name }}</span>
              <div class="r-identity__chips">
                <RChip size="x-small" variant="translucent">
                  {{ formatBytes(identity.file_size_bytes) }}
                </RChip>
                <HashChip
                  v-if="identity.content_hash"
                  label="MD5"
                  :value="identity.content_hash"
                  compact
                />
              </div>
            </div>
          </div>

          <div class="r-identity__actions">
            <RButton
              variant="text"
              prepend-icon="mdi-download"
              :disabled="uploading || deleting"
              @click="downloadIdentity"
            >
              {{ t("common.download") }}
            </RButton>
            <template v-if="canWrite">
              <RButton
                variant="text"
                prepend-icon="mdi-cloud-upload-outline"
                :disabled="uploading || deleting || !!pendingFile"
                @click="openUpload"
              >
                {{ t("platform.identity-replace") }}
              </RButton>
              <RButton
                variant="text"
                color="danger"
                prepend-icon="mdi-delete-outline"
                :loading="deleting"
                :disabled="uploading"
                @click="deleteIdentity"
              >
                {{ t("common.delete") }}
              </RButton>
            </template>
          </div>
        </section>

        <section v-if="pendingFile" class="r-identity__pending">
          <div class="r-identity__file">
            <RIcon icon="mdi-file-outline" size="24" />
            <div class="r-identity__file-body">
              <span class="r-identity__filename">{{ pendingFile.name }}</span>
              <RChip size="x-small" variant="translucent">
                {{ formatBytes(pendingFile.size) }}
              </RChip>
            </div>
          </div>
          <div class="r-identity__actions">
            <RButton
              variant="text"
              :disabled="uploading"
              @click="pendingFile = null"
            >
              {{ t("common.cancel") }}
            </RButton>
            <RButton
              variant="flat"
              color="primary"
              prepend-icon="mdi-cloud-upload-outline"
              :loading="uploading"
              @click="uploadIdentity"
            >
              {{
                identity
                  ? t("platform.identity-replace")
                  : t("platform.identity-upload")
              }}
            </RButton>
          </div>
        </section>
      </div>
    </RDropzone>

    <REmptyState
      v-else
      icon="mdi-account-key-outline"
      :title="t('platform.identity-empty')"
    />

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

.r-identity__content {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-identity__card,
.r-identity__pending {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-4);
  padding: var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
}

.r-identity__pending {
  border-color: color-mix(
    in srgb,
    var(--r-color-brand-primary) 40%,
    transparent
  );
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

html[data-bp~="sm-and-down"] .r-identity__card,
html[data-bp~="sm-and-down"] .r-identity__pending {
  align-items: stretch;
  flex-direction: column;
}

html[data-bp~="sm-and-down"] .r-identity__actions {
  justify-content: flex-start;
}
</style>
