<script setup lang="ts">
// ShowQRCodeDialog: emitter-driven QR for downloading a single ROM from a
// handheld/phone.
import { useQRCode } from "@vueuse/integrations/useQRCode";
import { onBeforeUnmount, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { waitForFormatDownload } from "@/app/islands/conversion/utils/waitForFormatDownload";
import romApi from "@/app/services/api/rom";
import type { DetailedRom, SimpleRom } from "@/app/stores/roms";
import { colorCanvas, colorOverlay } from "@/app/tokens";
import {
  getNintendoDSFiles,
  getDownloadLink,
  getDownloadPath,
  getSoleRomFile,
  isNintendoDSFile,
} from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RDialog, REmptyState, RSpinner } from "@/lib";

defineOptions({ inheritAttrs: false });

// Gallery roms come without `download_formats`. Of the extensions that get a
// QR code there, only these can convert to CIA, so only they are looked up.
const CIA_SOURCE_EXTENSIONS = ["3ds", "cci"];

const { t } = useI18n();
const show = ref(false);
const rom = ref<SimpleRom | null>(null);
const status = ref<"loading" | "converting" | "ready" | "error">("loading");
const errorHint = ref<string>();
const downloadLink = ref("");
let controller: AbortController | null = null;

// Rendered at 2x the largest display size so it stays sharp on HiDPI screens.
const qrCode = useQRCode(downloadLink, {
  margin: 1,
  width: 600,
  color: {
    dark: colorCanvas.bgDeep,
    light: colorOverlay.emphasisBg,
  },
});
// useQRCode keeps the previous image until the new one resolves; drop it so
// the next ROM never briefly shows the last ROM's code.
watch(downloadLink, () => (qrCode.value = ""));

function isDetailedRom(target: SimpleRom): target is DetailedRom {
  return "download_formats" in target;
}

function getRawLink(target: SimpleRom): string {
  const isNDSFile = isNintendoDSFile(target);
  const [dsFile] = getNintendoDSFiles(target);
  return getDownloadLink({
    rom: target,
    fileIDs: isNDSFile || !dsFile ? [] : [dsFile.id],
  });
}

async function load(target: SimpleRom) {
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;
  status.value = "loading";
  errorHint.value = undefined;
  try {
    let source = target;
    if (
      !isDetailedRom(target) &&
      CIA_SOURCE_EXTENSIONS.includes(target.fs_extension.toLowerCase())
    ) {
      const { data } = await romApi.getRom({ romId: target.id });
      if (signal.aborted) return;
      source = data;
    }
    const file = getSoleRomFile(source);
    if (
      file &&
      isDetailedRom(source) &&
      source.download_formats.includes("cia")
    ) {
      const download = { rom: source, fileIDs: [file.id], format: "cia" };
      status.value = "converting";
      // The server converts only for a signed-in user, and the 3DS opens the
      // link without a session, so the CIA has to exist before the code shows.
      const servable = await waitForFormatDownload(getDownloadPath(download), {
        signal,
      });
      if (signal.aborted) return;
      if (!servable) {
        status.value = "error";
        return;
      }
      downloadLink.value = getDownloadLink(download);
    } else {
      downloadLink.value = getRawLink(source);
    }
    status.value = "ready";
  } catch (err) {
    if (signal.aborted) return;
    errorHint.value = errorMessage(err);
    status.value = "error";
  }
}

function retry() {
  if (rom.value) void load(rom.value);
}

const openHandler = (romToView: SimpleRom) => {
  show.value = true;
  rom.value = romToView;
  void load(romToView);
};
useEmitterEvent("showQRCodeDialog", openHandler);
onBeforeUnmount(() => controller?.abort());

function closeDialog() {
  controller?.abort();
  show.value = false;
  rom.value = null;
}
</script>

<template>
  <RDialog v-model="show" icon="mdi-qrcode" width="380" @close="closeDialog">
    <template #header>
      <span>{{ t("rom.qr-scan-to-download") }}</span>
    </template>
    <template #header-actions>
      <DocsLink dialog docs="install-3ds-qr" :topic="t('rom.share-qr')" />
    </template>
    <template #content>
      <div class="r-qr">
        <p v-if="rom" class="r-qr__name" :title="rom.name ?? undefined">
          {{ rom.name }}
        </p>
        <p v-if="rom" class="r-qr__filename" :title="rom.fs_name">
          {{ rom.fs_name }}
        </p>
        <div
          class="r-qr__code-wrap"
          :class="{ 'r-qr__code-wrap--ready': status === 'ready' }"
        >
          <div
            v-if="status === 'loading' || status === 'converting'"
            class="r-qr__waiting"
            role="status"
          >
            <RSpinner />
            {{
              status === "converting"
                ? t("rom.qr-converting", { format: "CIA" })
                : t("common.loading")
            }}
          </div>
          <REmptyState
            v-else-if="status === 'error'"
            class="r-qr__error"
            variant="boxed"
            size="small"
            icon="mdi-alert-circle-outline"
            :title="t('rom.download-as-unavailable', { format: 'CIA' })"
            :hint="errorHint"
          >
            <template #actions>
              <RButton variant="flat" prepend-icon="mdi-refresh" @click="retry">
                {{ t("common.try-again") }}
              </RButton>
            </template>
          </REmptyState>
          <img
            v-else-if="qrCode"
            :src="qrCode"
            :alt="t('rom.qr-scan-to-download')"
            class="r-qr__code"
          />
        </div>
      </div>
    </template>
  </RDialog>
</template>

<style scoped>
.r-qr {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 4px;
}

.r-qr__name {
  margin: 0;
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
}

.r-qr__filename {
  margin: 0;
  font-size: 11px;
  color: var(--r-color-brand-primary);
  font-family: var(--r-font-family-mono, monospace);
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
}

.r-qr__code-wrap {
  box-sizing: content-box;
  width: 220px;
  min-height: 220px;
  margin: 20px 0px 0px;
  padding: 6px;
  display: grid;
  place-items: center;
}

.r-qr__code-wrap--ready {
  background: var(--r-color-overlay-emphasis-bg);
  border-radius: var(--r-radius-md);
  box-shadow: 0 8px 20px color-mix(in srgb, black 35%, transparent);
}

html[data-bp~="lg-and-up"] .r-qr__code-wrap {
  width: 300px;
  min-height: 300px;
}

.r-qr__waiting {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--r-space-3);
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-muted);
  text-align: center;
}

.r-qr__error {
  place-self: stretch;
  justify-content: center;
}

.r-qr__code {
  display: block;
  width: 100%;
  height: 100%;
}
</style>
