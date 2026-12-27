<script setup lang="ts">
// AddPhysicalGameDialog: manually add a game you own physically (cartridge,
// disc, boxed copy) that has no file on disk. The backend stores it as a
// file-less Rom (is_physical=true) and auto-links metadata by name/UPC in a
// single quick scan.
import { storeToRefs } from "pinia";
import { computed, defineAsyncComponent, ref } from "vue";
import { useI18n } from "vue-i18n";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import PlatformSelect from "@/app/components/shared/PlatformSelect.vue";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import storeGalleryRoms from "@/app/stores/galleryRoms";
import type { Platform } from "@/app/stores/platforms";
import storePlatforms from "@/app/stores/platforms";
import { RButton, RDialog, RForm, RTextField } from "@/lib";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";

// Pulls in ZXing (~700 KB); GlobalDialogs is mounted on every page.
const BarcodeScannerDialog = defineAsyncComponent(
  () => import("@/app/components/shared/BarcodeScannerDialog.vue"),
);

// Camera scanning needs getUserMedia in a secure context (HTTPS / localhost).
const canScanBarcode =
  typeof navigator !== "undefined" &&
  !!navigator.mediaDevices?.getUserMedia &&
  window.isSecureContext;

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const { mdAndUp } = useBreakpoint();
const snackbar = useSnackbar();

const platformsStore = storePlatforms();
const { filledPlatforms } = storeToRefs(platformsStore);
const galleryRoms = storeGalleryRoms();

const show = ref(false);
const submitting = ref(false);
const platformId = ref<number | null>(null);
const name = ref("");
const upc = ref("");
const scannerOpen = ref(false);

function onBarcodeDetected(code: string) {
  upc.value = code;
}

const canSubmit = computed(
  () => platformId.value != null && (name.value.trim() || upc.value.trim()),
);

const openHandler = (platform: Platform | null) => {
  platformId.value = platform?.id ?? null;
  name.value = "";
  upc.value = "";
  show.value = true;
};
useEmitterEvent("showAddPhysicalGameDialog", openHandler);

function close() {
  show.value = false;
}

async function submit() {
  if (submitting.value || platformId.value == null) return;
  if (!name.value.trim() && !upc.value.trim()) {
    snackbar.warning(t("rom.physical-name-or-upc-required"), {
      icon: "mdi-information",
    });
    return;
  }

  submitting.value = true;
  try {
    const { data } = await romApi.createPhysicalRom({
      platformId: platformId.value,
      name: name.value.trim() || undefined,
      upc: upc.value.trim() || undefined,
    });
    snackbar.success(t("rom.physical-game-added"), { icon: "mdi-check-bold" });
    show.value = false;

    // Refresh the gallery in place when it's showing this platform.
    if (galleryRoms.currentPlatform?.id === data.platform_id) {
      galleryRoms.invalidateWindows();
      await galleryRoms.fetchInitialMetadata();
    }
  } catch (err) {
    const e = err as {
      response?: { data?: { msg?: string; detail?: string } };
      message?: string;
    };
    snackbar.error(
      `${t("rom.physical-game-add-failed")}: ${
        e?.response?.data?.msg ||
        e?.response?.data?.detail ||
        e?.message ||
        t("common.unknown-error")
      }`,
      { icon: "mdi-close-circle" },
    );
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-cube-outline"
    :width="mdAndUp ? 520 : '95vw'"
    cancelable
    :cancel-disabled="submitting"
    @close="close"
  >
    <template #header>
      <span>{{ t("rom.add-physical-game") }}</span>
    </template>
    <template #header-actions>
      <DocsLink
        dialog
        docs="physical-games"
        :topic="t('rom.add-physical-game')"
      />
    </template>

    <template #content>
      <RForm class="r-apg__form" @submit="submit">
        <p class="r-apg__desc">{{ t("rom.add-physical-game-desc") }}</p>

        <PlatformSelect
          v-model="platformId"
          :items="filledPlatforms"
          :label="t('common.platform')"
          :placeholder="t('common.platform')"
          prefix-label="stacked"
          clearable
        />

        <RTextField
          v-model="name"
          :placeholder="t('rom.physical-game-name')"
          prefix-label="stacked"
        >
          <template #prefix-label>
            {{ t("rom.physical-game-name") }}
          </template>
        </RTextField>

        <RTextField
          v-model="upc"
          :placeholder="t('rom.physical-upc')"
          prefix-label="stacked"
          :append-inner-icon="canScanBarcode ? 'mdi-barcode-scan' : undefined"
          :append-inner-tooltip="
            canScanBarcode ? t('rom.barcode-scan-title') : undefined
          "
          @click:append-inner="scannerOpen = true"
        >
          <template #prefix-label>
            {{ t("rom.physical-upc") }}
          </template>
        </RTextField>
      </RForm>
    </template>

    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-plus"
        :disabled="!canSubmit || submitting"
        :loading="submitting"
        @click="submit"
      >
        {{ t("common.add") }}
      </RButton>
    </template>
  </RDialog>

  <BarcodeScannerDialog
    v-if="scannerOpen"
    v-model="scannerOpen"
    @detected="onBarcodeDetected"
  />
</template>

<style scoped>
.r-apg__form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.r-apg__desc {
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}
</style>
