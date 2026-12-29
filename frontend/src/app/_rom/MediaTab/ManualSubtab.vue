<script setup lang="ts">
// ManualSubtab: the Media tab's Manual panel. Surfaces the scraped primary
// manual plus any manual-category files sitting in the ROM folder, picking the
// viewer by extension. A comic book archive is only offered for download. An
// entry selector appears when more than one manual exists. The panel doubles
// as a drag-and-drop upload target.
//
// Like ArtworkSubtab, it owns its own scroll (flex column filling the Media
// tab's content height) so the viewer keeps its internal scroll and switching
// subtabs never forces an outer scrollbar.
import { computed, defineAsyncComponent, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import DeleteManualDialog from "@/app/_rom/MediaTab/DeleteManualDialog.vue";
import ManualUploadTargetDialog from "@/app/_rom/MediaTab/ManualUploadTargetDialog.vue";
import { useFieldLock } from "@/app/_rom/MediaTab/useFieldLock";
import FieldLockButton from "@/app/components/EditRom/FieldLockButton.vue";
import { useCan } from "@/app/composables/useCan";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import { errorMessage } from "@/app/utils/errorMessage";
import {
  type DocumentViewerKind,
  documentViewerKind,
  versionedResourceUrl,
  versionedRomFileUrl,
} from "@/app/utils/romFiles";
import { RButton, RDropzone, REmptyState, RSelect } from "@/lib";
import ComicArchivePanel from "./ComicArchivePanel.vue";

const PdfViewer = defineAsyncComponent(
  () => import("@/app/_rom/MediaTab/PdfViewer/PdfViewer.vue"),
);
const MarkdownViewer = defineAsyncComponent(
  () => import("@/app/_rom/MediaTab/MarkdownViewer.vue"),
);
const TextViewer = defineAsyncComponent(
  () => import("@/app/_rom/MediaTab/TextViewer.vue"),
);

const props = defineProps<{
  rom: DetailedRom;
  /** Drop the header Upload button when the parent renders it elsewhere
   *  (through the exposed `openUpload`). */
  hideUpload?: boolean;
  /** Whether this panel may mount the PDF viewer (one per page, see
   *  MediaTab). */
  pdfActive?: boolean;
}>();
const snackbar = useSnackbar();
const { refetchRom } = useRomSync();
const { t } = useI18n();

// Every manual endpoint (upload / redownload / delete) gates on the ROM write
// grant, so a read-only user gets the viewer without any upload affordance.
const canEdit = useCan("rom.edit");
const manualLock = useFieldLock(() => props.rom, "url_manual");

// ---------- Manual entries ----------
type ManualEntry = {
  id: string;
  label: string;
  url: string;
  isPrimary: boolean;
  fileName: string;
  /** Backing rom file, absent for the scraped manual (a resource, not a file),
   *  which is what reading progress is keyed on. */
  fileId: number | null;
  kind: DocumentViewerKind;
};

const manualEntries = computed<ManualEntry[]>(() => {
  const entries: ManualEntry[] = [];
  if (props.rom.has_manual && props.rom.path_manual) {
    entries.push({
      id: "primary",
      label: t("rom.scraped-manual"),
      url: versionedResourceUrl(props.rom.path_manual, props.rom.updated_at),
      isPrimary: true,
      fileName: props.rom.path_manual.split("/").pop() ?? "",
      fileId: null,
      kind: documentViewerKind(props.rom.path_manual),
    });
  }
  for (const file of props.rom.files ?? []) {
    if (file.category === "manual") {
      entries.push({
        id: `file-${file.id}`,
        label: file.file_name.replace(/\.[^.]+$/, ""),
        url: versionedRomFileUrl(file),
        isPrimary: false,
        fileName: file.file_name,
        fileId: file.id,
        kind: documentViewerKind(file.file_name),
      });
    }
  }
  return entries;
});

const selectedManualId = ref<string>("");
let previousManualIds = new Set<string>();

watch(
  manualEntries,
  (entries) => {
    const currentIds = new Set(entries.map((e) => e.id));
    if (entries.length === 0) {
      selectedManualId.value = "";
    } else {
      // If a new entry appears after a prior snapshot, select it so the user
      // lands on the manual they just uploaded.
      const added = entries.filter((e) => !previousManualIds.has(e.id));
      if (added.length > 0 && previousManualIds.size > 0) {
        selectedManualId.value = added[added.length - 1]!.id;
      } else if (!entries.some((e) => e.id === selectedManualId.value)) {
        selectedManualId.value = entries[0]!.id;
      }
    }
    previousManualIds = currentIds;
  },
  { immediate: true },
);

const selectedManual = computed(() =>
  manualEntries.value.find((e) => e.id === selectedManualId.value),
);
const manualItems = computed(() =>
  manualEntries.value.map((e) => ({ title: e.label, value: e.id })),
);

// ---------- Upload / refresh plumbing ----------
// The filled viewer is wrapped in an overlay RDropzone (drag files onto the
// manual to add another); the header's Upload button opens its picker.
const manualDz = ref<InstanceType<typeof RDropzone> | null>(null);
const canUploadMore = computed(
  () => manualEntries.value.length > 0 && canEdit.value,
);

function openUpload() {
  manualDz.value?.open();
}

defineExpose({ canUpload: canUploadMore, openUpload });
const redownloadingManual = ref(false);
const uploadDialog = ref<InstanceType<typeof ManualUploadTargetDialog> | null>(
  null,
);
const deleteDialog = ref<InstanceType<typeof DeleteManualDialog> | null>(null);

function handleManualFiles(files: File[]) {
  if (files.length === 0) return;
  uploadDialog.value?.open({ rom: props.rom, files });
}

async function redownloadManual() {
  if (redownloadingManual.value) return;
  redownloadingManual.value = true;
  try {
    await romApi.redownloadManual({ romId: props.rom.id });
    await refetchRom(props.rom.id);
    snackbar.success(t("rom.manual-redownloaded"), {
      icon: "mdi-check-bold",
    });
  } catch (error: unknown) {
    snackbar.error(
      t("rom.manual-redownload-failed", { error: errorMessage(error) }),
      {
        icon: "mdi-close-circle",
      },
    );
  } finally {
    redownloadingManual.value = false;
  }
}

function requestDeleteManual() {
  const entry = selectedManual.value;
  if (!entry) return;
  deleteDialog.value?.open({
    rom: props.rom,
    isPrimary: entry.isPrimary,
    fileId: entry.fileId ?? undefined,
  });
}
</script>

<template>
  <div class="r-manual">
    <!-- The subtab label in the sidebar already names the section, so the
         header skips a redundant title. -->
    <header
      v-if="
        manualEntries.length > 1 || canEdit || (canUploadMore && !hideUpload)
      "
      class="r-manual__head"
    >
      <RSelect
        v-if="manualEntries.length > 1"
        v-model="selectedManualId"
        :items="manualItems"
        :aria-label="t('rom.manual')"
        density="compact"
        variant="outlined"
        hide-details
        class="r-manual__select"
      />
      <FieldLockButton
        v-if="canEdit"
        class="r-manual__lock"
        :locked="manualLock.isLocked()"
        :loading="manualLock.saving.value"
        @toggle="manualLock.toggle"
      />
      <RButton
        v-if="canUploadMore && !hideUpload"
        variant="outlined"
        size="small"
        prepend-icon="mdi-cloud-upload-outline"
        @click="openUpload"
      >
        {{ t("common.upload") }}
      </RButton>
    </header>

    <REmptyState
      v-if="manualEntries.length === 0 && !canEdit"
      :title="t('rom.manual-empty')"
    />

    <RDropzone
      v-else-if="manualEntries.length === 0"
      :title="t('rom.manual-empty')"
      :hint="t('common.dropzone-hint')"
      :active-title="t('common.dropzone-drag-over')"
      :input-label="t('rom.upload-manual')"
      accept="application/pdf,.md,.txt,.cbz,.cbr"
      multiple
      @files="handleManualFiles"
    >
      <template v-if="rom.url_manual" #actions>
        <RButton
          variant="outlined"
          prepend-icon="mdi-cloud-download-outline"
          :loading="redownloadingManual"
          :disabled="redownloadingManual"
          @click.stop="redownloadManual"
        >
          {{ t("rom.redownload") }}
        </RButton>
      </template>
    </RDropzone>

    <RDropzone
      v-if="selectedManual"
      ref="manualDz"
      overlay
      :disabled="!canEdit"
      class="r-manual__fill"
      :release-label="t('common.dropzone-drag-over')"
      :input-label="t('rom.upload-manual')"
      accept="application/pdf,.md,.txt,.cbz,.cbr"
      multiple
      @files="handleManualFiles"
    >
      <div class="r-manual__viewer">
        <MarkdownViewer
          v-if="selectedManual.kind === 'md'"
          :key="`${selectedManual.id}-${rom.updated_at}-md`"
          :url="selectedManual.url"
          :rom-id="rom.id"
          :file-id="selectedManual.fileId ?? undefined"
          :deletable="canEdit"
          :redownloadable="canEdit && !!rom.url_manual"
          :redownloading="redownloadingManual"
          @delete="requestDeleteManual"
          @redownload="redownloadManual"
        />
        <ComicArchivePanel
          v-else-if="selectedManual.kind === 'comic'"
          :url="selectedManual.url"
          :file-name="selectedManual.fileName"
          :deletable="canEdit"
          @delete="requestDeleteManual"
        />
        <TextViewer
          v-else-if="selectedManual.kind === 'text'"
          :key="`${selectedManual.id}-${rom.updated_at}-txt`"
          :url="selectedManual.url"
          :rom-id="rom.id"
          :file-id="selectedManual.fileId ?? undefined"
          :deletable="canEdit"
          @delete="requestDeleteManual"
        />
        <PdfViewer
          v-else-if="pdfActive"
          :key="selectedManual.url"
          :pdf-url="selectedManual.url"
          :rom-id="rom.id"
          :file-id="selectedManual.fileId ?? undefined"
          :deletable="canEdit"
          :redownloadable="canEdit && !!rom.url_manual"
          :redownloading="redownloadingManual"
          @delete="requestDeleteManual"
          @redownload="redownloadManual"
        />
      </div>
    </RDropzone>

    <ManualUploadTargetDialog ref="uploadDialog" />
    <DeleteManualDialog ref="deleteDialog" />
  </div>
</template>

<style scoped>
.r-manual {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--r-color-border-strong) transparent;
}

/* Header: hosts the manual entry selector (when more than one manual) and
   the Upload button, pushed to the right. */
.r-manual__head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

/* Manual entry selector: capped width so it doesn't stretch to fill the
   row. */
.r-manual__select {
  max-width: 360px;
  min-width: 200px;
  flex-shrink: 1;
}

.r-manual__lock {
  margin-left: auto;
}

/* Overlay-mode RDropzone wrapping the viewer must fill the panel height so
   the inner viewer can stretch to 100%. The min-height keeps the flex chain
   from collapsing the viewer to zero. */
.r-manual__fill {
  flex: 1;
  min-height: 30rem;
  display: flex;
  flex-direction: column;
}

/* On mobile the details view scrolls as one document (GameDetails unwinds its
   fixed-height chain), so no ancestor hands the viewer a height to fill. Pin
   it to a slice of the viewport instead. */
html[data-bp~="sm-and-down"] .r-manual__fill {
  flex: none;
  height: 70vh;
  height: 70dvh;
  min-height: 20rem;
}

/* Viewer: fills the available panel height so the inner PDF / Markdown uses
   100% and only its own scroll triggers. */
.r-manual__viewer {
  flex: 1;
  min-height: 0;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-bg-elevated);
}
</style>
