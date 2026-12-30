<script setup lang="ts">
// Firmware sets are small (dozens, not tens of thousands), so fetch the whole
// missing set once and narrow it in memory rather than refetching.
import { storeToRefs } from "pinia";
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useTaskCompletion } from "@/app/_library-management/useTaskCompletion";
import CachedPlatformIcon from "@/app/components/shared/CachedPlatformIcon.vue";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import PlatformSelect from "@/app/components/shared/PlatformSelect.vue";
import { useConfirm } from "@/app/composables/useConfirm";
import { useFetchState } from "@/app/composables/useFetchState";
import { useSnackbar } from "@/app/composables/useSnackbar";
import firmwareApi from "@/app/services/api/firmware";
import taskApi from "@/app/services/api/task";
import storePlatforms, { type Platform } from "@/app/stores/platforms";
import { formatBytes } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import {
  RButton,
  REmptyState,
  RIcon,
  RMenu,
  RMenuItem,
  RSkeletonBlock,
  RTag,
} from "@/lib";
import { useLoadingPhase } from "@/lib/composables/useLoadingPhase";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const platformsStore = storePlatforms();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { awaitTask } = useTaskCompletion();

const { allPlatforms } = storeToRefs(platformsStore);

const cleaningUp = ref(false);
const selectedPlatformIds = ref<number[]>([]);

const {
  state: missingFirmware,
  isLoading: loading,
  execute: fetchMissingFirmware,
} = useFetchState(
  () => firmwareApi.getFirmware({ missing: true }).then(({ data }) => data),
  [],
  {
    onSuccess: (data) => {
      // A cleanup can leave a selected platform with nothing left to show.
      const stillAffected = new Set(data.map((f) => f.platform_id));
      selectedPlatformIds.value = selectedPlatformIds.value.filter((id) =>
        stillAffected.has(id),
      );
    },
    onError: (err) => {
      snackbar.error(
        t("settings.couldnt-fetch-missing-firmware", {
          error: errorMessage(err),
        }),
      );
    },
  },
);

// Offering an unaffected platform would filter the list down to nothing.
const affectedPlatforms = computed<Platform[]>(() => {
  const affected = new Set(missingFirmware.value.map((f) => f.platform_id));
  return allPlatforms.value
    .filter((p) => affected.has(p.id))
    .sort((a, b) => a.display_name.localeCompare(b.display_name));
});

const platformById = computed(
  () => new Map(affectedPlatforms.value.map((p) => [p.id, p])),
);

const rows = computed(() => {
  const picked = new Set(selectedPlatformIds.value);
  return missingFirmware.value
    .filter((f) => picked.size === 0 || picked.has(f.platform_id))
    .map((f) => ({
      firmware: f,
      platform: platformById.value.get(f.platform_id),
    }));
});

// Only the first load shows a skeleton; a refetch keeps the current rows up.
const phase = useLoadingPhase(
  () => loading.value && missingFirmware.value.length === 0,
  () => rows.value.length === 0,
);

const selectedPlatformsLabel = computed(() =>
  selectedPlatformIds.value
    .map((id) => platformById.value.get(id)?.display_name)
    .filter(Boolean)
    .join(", "),
);

async function cleanupAll() {
  const platformLabel = selectedPlatformsLabel.value
    ? ` ${t("common.for")} ${selectedPlatformsLabel.value}`
    : "";
  // No typed gate here (unlike the ROM cleanup): the files are already gone
  // from disk, so this only drops rows that point at nothing.
  const ok = await confirm({
    title: t("common.confirm-deletion"),
    body: t("settings.cleanup-firmware-confirm", { platform: platformLabel }),
    confirmText: t("settings.cleanup-all"),
    tone: "danger",
  });
  if (!ok) return;
  cleaningUp.value = true;
  try {
    const body = selectedPlatformIds.value.length
      ? { platform_ids: selectedPlatformIds.value }
      : {};
    const { data } = await taskApi.runTask("cleanup_missing_firmware", body);
    snackbar.success(t("settings.cleanup-firmware-queued"));
    if (await awaitTask(data.task_id)) await fetchMissingFirmware();
  } catch (err) {
    snackbar.error(
      t("settings.couldnt-queue-cleanup", { error: errorMessage(err) }),
    );
  } finally {
    cleaningUp.value = false;
  }
}
</script>

<template>
  <div class="r-missing-fw">
    <div class="r-missing-fw__toolbar">
      <PlatformSelect
        v-model="selectedPlatformIds"
        :items="affectedPlatforms"
        multiple
        closable-chips
        clearable
        prefix-label="inline"
        :search-placeholder="t('common.search')"
        :placeholder="t('common.all')"
        hide-details
        class="r-missing-fw__platform-select"
      >
        <template #prefix-label>
          <RIcon icon="mdi-controller" size="14" />
          {{ t("common.platform") }}
        </template>
      </PlatformSelect>
      <div class="r-missing-fw__actions">
        <DocsLink
          docs="firmware-missing"
          :topic="t('settings.missing-firmware-tab')"
        />
        <RTag
          v-if="!loading"
          prepend-icon="mdi-memory"
          :text="rows.length"
          tone="neutral"
          class="r-missing-fw__count"
        />
        <RMenu location="bottom end" :offset="6" width="240px">
          <template #activator="{ props: activatorProps }">
            <RButton
              v-bind="activatorProps"
              variant="outlined"
              surface
              icon="mdi-dots-vertical"
              rounded="circle"
              :loading="cleaningUp"
              :aria-label="t('settings.missing-firmware-actions')"
            />
          </template>
          <RMenuItem
            :label="t('settings.cleanup-all')"
            icon="mdi-delete-outline"
            variant="danger"
            :disabled="cleaningUp || phase !== 'content'"
            @click="cleanupAll"
          />
        </RMenu>
      </div>
    </div>

    <REmptyState
      v-if="phase === 'empty'"
      data-test="missing-firmware-empty"
      icon="mdi-memory"
      :title="t('settings.missing-firmware-none')"
    />
    <div v-else-if="phase !== 'idle'" class="r-missing-fw__list">
      <ul class="r-missing-fw__rows">
        <template v-if="phase === 'skeleton'">
          <li v-for="n in 4" :key="n" class="r-missing-fw__row">
            <RSkeletonBlock :width="16" :height="16" />
            <div class="r-missing-fw__row-body">
              <RSkeletonBlock :width="180" :height="10" />
              <RSkeletonBlock :width="260" :height="8" />
            </div>
            <RSkeletonBlock :width="90" :height="10" />
            <RSkeletonBlock :width="48" :height="10" />
          </li>
        </template>
        <template v-else>
          <li
            v-for="{ firmware, platform } in rows"
            :key="firmware.id"
            data-test="missing-firmware-row"
            class="r-missing-fw__row r-asset-fade"
          >
            <RIcon
              icon="mdi-file-question-outline"
              size="16"
              color="var(--r-color-danger-fg)"
            />
            <div class="r-missing-fw__row-body">
              <span class="r-missing-fw__row-name">
                {{ firmware.file_name }}
              </span>
              <span class="r-missing-fw__row-path">
                {{ firmware.file_path }}
              </span>
            </div>
            <span v-if="platform" class="r-missing-fw__row-platform">
              <CachedPlatformIcon
                :slug="platform.slug"
                :fs-slug="platform.fs_slug"
                :name="platform.display_name"
                :size="16"
              />
              {{ platform.display_name }}
            </span>
            <span class="r-missing-fw__row-size">
              {{ formatBytes(firmware.file_size_bytes) }}
            </span>
          </li>
        </template>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.r-missing-fw {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.r-missing-fw__toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
}

.r-missing-fw__platform-select {
  flex: 1;
  min-width: 0;
  max-width: 480px;
}

.r-missing-fw__actions {
  display: flex;
  align-self: stretch;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}

/* Stretched to the toolbar row and pill-shaped to pair with the kebab. */
.r-missing-fw__count {
  align-self: stretch;
  border-radius: var(--r-radius-pill);
}

.r-missing-fw__list {
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-bg-elevated);
}

.r-missing-fw__rows {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: calc(100dvh - 300px);
  overflow-y: auto;
}

.r-missing-fw__row {
  display: grid;
  grid-template-columns: auto 1fr auto auto;
  gap: 12px;
  align-items: center;
  padding: 10px 12px;
  border-bottom: 1px solid var(--r-color-border);
}
.r-missing-fw__row:last-child {
  border-bottom: 0;
}

.r-missing-fw__row-body {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.r-missing-fw__row-name {
  font-size: 13px;
  font-weight: var(--r-font-weight-medium);
  color: var(--r-color-fg-muted);
  text-decoration: line-through;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-missing-fw__row-path {
  font-size: 11px;
  color: var(--r-color-fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-missing-fw__row-platform {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--r-color-fg-muted);
  white-space: nowrap;
}

.r-missing-fw__row-size {
  font-size: 12px;
  color: var(--r-color-fg-faint);
  white-space: nowrap;
}
</style>
