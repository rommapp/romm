<script setup lang="ts">
// PdfViewer (v2): RPdfViewer for a game's document, with the reading position
// saved per user and the actions of its file.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { useReadingProgress } from "@/composables/useReadingProgress";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton } from "@/lib";
import { RPdfViewer } from "@/lib/media/RPdfViewer";

const props = defineProps<{
  pdfUrl: string;
  /** Without both ids, the reading position isn't saved. */
  romId?: number;
  fileId?: number | undefined;
  /** Show a danger-tinted delete button at the end of the toolbar. */
  deletable?: boolean;
  /** Show a re-download button when a scraped source URL exists for this manual. */
  redownloadable?: boolean;
  /** Drive the re-download button's loading/disabled state. */
  redownloading?: boolean;
}>();

const emit = defineEmits<{
  delete: [];
  redownload: [];
}>();

// Where scripts/pdfjsAssets.ts puts the files.
const PDFJS_ASSETS_URL = "/assets/pdfjs";

const { t } = useI18n();
const snackbar = useSnackbar();

const romIdRef = computed(() => props.romId ?? 0);
const fileIdRef = computed(() =>
  props.romId != null && props.fileId != null ? props.fileId : null,
);
const { restore, setPage } = useReadingProgress(romIdRef, fileIdRef);

async function savedPage(): Promise<number | null> {
  return (await restore()).lastPage;
}
</script>

<template>
  <RPdfViewer
    :src="pdfUrl"
    :assets-url="PDFJS_ASSETS_URL"
    :find-start-page="savedPage"
    @page-change="setPage"
    @print-failed="snackbar.error(t('rom.pdf-print-failed'))"
  >
    <template #actions>
      <RButton
        v-if="redownloadable"
        variant="text"
        size="small"
        icon="mdi-cloud-download-outline"
        :tooltip="t('rom.redownload')"
        :aria-label="t('rom.redownload')"
        :loading="redownloading"
        :disabled="redownloading"
        @click="emit('redownload')"
      />
      <RButton
        v-if="deletable"
        variant="text"
        size="small"
        color="danger"
        icon="mdi-delete-outline"
        :tooltip="t('common.delete')"
        :aria-label="t('common.delete')"
        @click="emit('delete')"
      />
    </template>
  </RPdfViewer>
</template>
