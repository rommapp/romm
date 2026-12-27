<script setup lang="ts">
// WalkthroughSubtab: the Media tab's Walkthrough panel. Surfaces
// walkthrough-category files (uploaded, or fetched from a GameFAQs guide URL),
// picking the viewer by extension. A comic book archive is only offered for
// download. Mirrors ManualSubtab's chrome, plus an "add from GameFAQs URL"
// affordance.
import axios from "axios";
import { computed, defineAsyncComponent, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useCan } from "@/app/composables/useCan";
import { useConfirm } from "@/app/composables/useConfirm";
import {
  ROM_UPLOAD_FOLDERS,
  useRomFileUpload,
} from "@/app/composables/useRomFileUpload";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import { toBrowserLocale } from "@/app/utils";
import {
  type DocumentViewerKind,
  documentViewerKind,
  versionedRomFileUrl,
} from "@/app/utils/romFiles";
import { RButton, RDropzone, RSelect, RTextField } from "@/lib";
import ComicArchivePanel from "./ComicArchivePanel.vue";

const PdfViewer = defineAsyncComponent(
  () => import("@/app/components/GameDetails/PdfViewer.vue"),
);
const MarkdownViewer = defineAsyncComponent(
  () => import("@/app/components/GameDetails/MarkdownViewer.vue"),
);
const TextViewer = defineAsyncComponent(
  () => import("@/app/components/GameDetails/TextViewer.vue"),
);

function errorMessage(err: unknown): string {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === "string" && detail) return detail;
    return err.message;
  }
  return err instanceof Error ? err.message : String(err);
}

type WalkthroughEntry = {
  id: string;
  fileId: number;
  fileName: string;
  label: string;
  url: string;
  kind: DocumentViewerKind;
};

const props = defineProps<{
  rom: DetailedRom;
  /** Drop the Upload button when the parent renders it elsewhere (through
   *  the exposed `openUpload`). */
  hideUpload?: boolean;
  /** Whether this panel may mount the PDF viewer (one per page, see
   *  MediaTab). */
  pdfActive?: boolean;
}>();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { refetchRom } = useRomSync();
const { uploadFiles } = useRomFileUpload();
const { t, locale } = useI18n();

// Adding and removing walkthroughs both ride the ROMS write grant, matching
// the sibling manual routes.
const canEdit = useCan("rom.edit");

const entries = computed<WalkthroughEntry[]>(() => {
  const out: WalkthroughEntry[] = [];
  for (const file of props.rom.files ?? []) {
    if (file.category !== "walkthrough") continue;
    out.push({
      id: `file-${file.id}`,
      fileId: file.id,
      fileName: file.file_name,
      // Prefer the scraped guide title when present, or else the file name.
      label: file.doc_meta?.title ?? file.file_name.replace(/\.[^.]+$/, ""),
      url: versionedRomFileUrl(file),
      kind: documentViewerKind(file.file_name),
    });
  }
  return out;
});

const selectedId = ref<string>("");
let previousIds = new Set<string>();

watch(
  entries,
  (list) => {
    const currentIds = new Set(list.map((e) => e.id));
    if (list.length === 0) {
      selectedId.value = "";
    } else {
      const added = list.filter((e) => !previousIds.has(e.id));
      if (added.length > 0 && previousIds.size > 0) {
        selectedId.value = added[added.length - 1]!.id;
      } else if (!list.some((e) => e.id === selectedId.value)) {
        selectedId.value = list[0]!.id;
      }
    }
    previousIds = currentIds;
  },
  { immediate: true },
);

const selected = computed(() =>
  entries.value.find((e) => e.id === selectedId.value),
);
const selectItems = computed(() =>
  entries.value.map((e) => ({ title: e.label, value: e.id })),
);

async function refreshRom() {
  await refetchRom(props.rom.id);
}

// ---------- Single-file -> folder conversion ----------
async function confirmFolderConversionIfNeeded(): Promise<boolean> {
  if (!props.rom.has_simple_single_file) return true;
  return confirm({
    title: t("rom.convert-to-folder-title"),
    body: t("rom.convert-to-folder-body"),
    tone: "warning",
  });
}

// ---------- Upload ----------
const walkthroughDz = ref<InstanceType<typeof RDropzone> | null>(null);
const canUpload = computed(() => entries.value.length > 0 && canEdit.value);

function openUpload() {
  walkthroughDz.value?.open();
}

defineExpose({ canUpload, openUpload });

async function handleFiles(files: File[]) {
  await uploadFiles(props.rom, ROM_UPLOAD_FOLDERS.walkthrough, files);
}

// ---------- Add from GameFAQs URL ----------
const gamefaqsUrl = ref("");
const addingUrl = ref(false);

async function addFromUrl() {
  const url = gamefaqsUrl.value.trim();
  if (!url || addingUrl.value) return;
  if (!(await confirmFolderConversionIfNeeded())) return;
  addingUrl.value = true;
  try {
    const { data } = await romApi.addGamefaqsWalkthrough({
      romId: props.rom.id,
      url,
    });
    gamefaqsUrl.value = "";
    await refreshRom();
    const message = data.archived_at
      ? t("rom.walkthrough-added-archived", {
          date: new Date(data.archived_at).toLocaleDateString(
            toBrowserLocale(locale.value),
            { dateStyle: "medium" },
          ),
        })
      : t("rom.walkthrough-added");
    snackbar.success(message, { icon: "mdi-check-bold" });
  } catch (error: unknown) {
    snackbar.error(
      t("rom.walkthrough-add-failed", { error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    addingUrl.value = false;
  }
}

// ---------- Delete ----------
async function requestDelete() {
  const entry = selected.value;
  if (!entry) return;
  const ok = await confirm({
    title: t("rom.walkthrough"),
    body: t("rom.delete-track-body-named", { name: entry.label }),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  try {
    await romApi.deleteWalkthroughFile({
      romId: props.rom.id,
      fileId: entry.fileId,
    });
    await refreshRom();
    snackbar.success(t("rom.walkthrough-removed"), { icon: "mdi-check-bold" });
  } catch (error: unknown) {
    snackbar.error(
      t("rom.walkthrough-remove-failed", { error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  }
}
</script>

<template>
  <div class="r-wt">
    <header class="r-wt__head">
      <RSelect
        v-if="entries.length > 1"
        v-model="selectedId"
        :items="selectItems"
        :aria-label="t('rom.walkthrough')"
        density="compact"
        variant="outlined"
        hide-details
        class="r-wt__select"
      />
      <span class="r-wt__spacer" />
      <div v-if="canEdit" class="r-wt__url">
        <RTextField
          v-model="gamefaqsUrl"
          class="r-wt__url-field"
          :placeholder="t('rom.walkthrough-url-label')"
          density="compact"
          variant="outlined"
          hide-details
          @keyup.enter="addFromUrl"
        />
        <RButton
          variant="outlined"
          size="small"
          prepend-icon="mdi-link-variant"
          :loading="addingUrl"
          :disabled="addingUrl || !gamefaqsUrl.trim()"
          @click="addFromUrl"
        >
          {{ t("rom.add-walkthrough-from-url") }}
        </RButton>
      </div>
    </header>

    <RDropzone
      v-if="entries.length === 0"
      :disabled="!canEdit"
      :title="t('rom.walkthrough-empty')"
      :hint="t('common.dropzone-hint')"
      :active-title="t('common.dropzone-drag-over')"
      :input-label="t('rom.upload-walkthrough')"
      accept="application/pdf,.md,.txt,.html,.htm,.cbz,.cbr"
      multiple
      @files="handleFiles"
    />

    <RDropzone
      v-if="selected"
      ref="walkthroughDz"
      overlay
      class="r-wt__fill"
      :disabled="!canEdit"
      :release-label="t('common.dropzone-drag-over')"
      :input-label="t('rom.upload-walkthrough')"
      accept="application/pdf,.md,.txt,.html,.htm,.cbz,.cbr"
      multiple
      @files="handleFiles"
    >
      <div class="r-wt__viewer">
        <MarkdownViewer
          v-if="selected.kind === 'md'"
          :key="`${selected.id}-${rom.updated_at}-md`"
          :url="selected.url"
          :rom-id="rom.id"
          :file-id="selected.fileId"
          :deletable="canEdit"
          @delete="requestDelete"
        />
        <ComicArchivePanel
          v-else-if="selected.kind === 'comic'"
          :url="selected.url"
          :file-name="selected.fileName"
          :deletable="canEdit"
          @delete="requestDelete"
        />
        <TextViewer
          v-else-if="selected.kind === 'text'"
          :key="`${selected.id}-${rom.updated_at}-txt`"
          :url="selected.url"
          :rom-id="rom.id"
          :file-id="selected.fileId"
          :deletable="canEdit"
          @delete="requestDelete"
        />
        <PdfViewer
          v-else-if="pdfActive"
          :key="selected.url"
          :pdf-url="selected.url"
          :rom-id="rom.id"
          :file-id="selected.fileId"
          :deletable="canEdit"
          @delete="requestDelete"
        />
      </div>
    </RDropzone>

    <div v-if="canUpload && !hideUpload">
      <RButton
        block
        variant="outlined"
        size="small"
        prepend-icon="mdi-cloud-upload-outline"
        @click="openUpload"
      >
        {{ t("common.upload") }}
      </RButton>
    </div>
  </div>
</template>

<style scoped>
.r-wt {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--r-color-border-strong) transparent;
}
.r-wt__head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
  flex-wrap: wrap;
}
.r-wt__spacer {
  flex: 1;
}
.r-wt__select {
  max-width: 360px;
  min-width: 200px;
}
.r-wt__url {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 260px;
}
.r-wt__fill {
  flex: 1;
  min-height: 30rem;
  display: flex;
  flex-direction: column;
}
/* Phones: the entry picker and the URL form each take a full row, with the
   field shrinking so the "add from URL" button never pushes past the edge. */
html[data-bp~="sm-and-down"] .r-wt__spacer {
  display: none;
}
html[data-bp~="sm-and-down"] .r-wt__select,
html[data-bp~="sm-and-down"] .r-wt__url {
  flex: 1 1 100%;
  min-width: 0;
  max-width: none;
}
html[data-bp~="sm-and-down"] .r-wt__url-field {
  flex: 1;
  min-width: 0;
}
.r-wt__viewer {
  flex: 1;
  min-height: 0;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-bg-elevated);
}
</style>
