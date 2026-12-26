<script setup lang="ts">
// DeleteManualDialog: confirms removing the primary manual from a ROM or
// a single manual file (multi-manual ROMs). The emitter payload picks the
// scope.
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import type { Events } from "@/app/types/emitter";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RDialog, RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const snackbar = useSnackbar();
const { refetchRom } = useRomSync();

const show = ref(false);
const rom = ref<DetailedRom | null>(null);
const isPrimary = ref(false);
const fileId = ref<number | undefined>(undefined);
const deleting = ref(false);

const handleShow = (payload: Events["showDeleteManualDialog"]) => {
  rom.value = payload.rom;
  isPrimary.value = payload.isPrimary;
  fileId.value = payload.fileId;
  show.value = true;
};
useEmitterEvent("showDeleteManualDialog", handleShow);

async function deleteManual() {
  if (!rom.value || deleting.value) return;
  deleting.value = true;
  const romId = rom.value.id;
  const primary = isPrimary.value;
  try {
    if (primary) {
      await romApi.removeManual({ romId });
    } else if (fileId.value !== undefined) {
      await romApi.deleteManualFile({ romId, fileId: fileId.value });
    }
    await refetchRom(romId);
    snackbar.success(
      t(primary ? "rom.manual-removed" : "rom.manual-file-removed"),
      { icon: "mdi-check-bold" },
    );
    closeDialog();
  } catch (error: unknown) {
    snackbar.error(
      t(
        primary ? "rom.manual-remove-failed" : "rom.manual-file-remove-failed",
        { error: errorMessage(error) },
      ),
      { icon: "mdi-close-circle" },
    );
  } finally {
    deleting.value = false;
  }
}

function closeDialog() {
  show.value = false;
  rom.value = null;
  isPrimary.value = false;
  fileId.value = undefined;
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-delete-outline"
    width="440"
    cancelable
    :cancel-disabled="deleting"
    @close="closeDialog"
  >
    <template #header>
      <span>{{ t("rom.delete-manual-confirm-title") }}</span>
    </template>
    <template #content>
      <div class="r-del-manual">
        <div class="r-del-manual__icon">
          <RIcon icon="mdi-file-document-remove-outline" size="32" />
        </div>
        <p class="r-del-manual__body">
          {{ t("rom.delete-manual-confirm-body") }}
        </p>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="translucent"
        color="error"
        prepend-icon="mdi-delete"
        :loading="deleting"
        :disabled="deleting"
        @click="deleteManual"
      >
        {{ t("rom.delete-manual-button") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-del-manual {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 12px;
  padding: 4px 4px 8px;
}

.r-del-manual__icon {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: color-mix(
    in srgb,
    var(--r-color-status-base-danger) 14%,
    transparent
  );
  color: var(--r-color-danger-fg);
  display: grid;
  place-items: center;
}

.r-del-manual__body {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: 13px;
  line-height: 1.5;
  max-width: 340px;
}
</style>
