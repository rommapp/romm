<script setup lang="ts">
// MarkdownViewer (v2): renders a Markdown (.md) manual with the same v2
// chrome as PdfViewer. Manuals can be PDF or Markdown; MediaTab picks the
// viewer by extension. The file is fetched as text and handed to MdPreview
// (md-editor-v3), the same renderer used by NotesTab.
import { computed, nextTick, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useReadingProgress } from "@/app/_rom/MediaTab/useReadingProgress";
import MdPreview from "@/app/components/shared/markdownPreview";
import { useFetchState } from "@/app/composables/useFetchState";
import { useThemeMode } from "@/app/composables/useThemeMode";
import { RButton, REmptyState, RProgressLinear, RSpinner } from "@/lib";

const props = defineProps<{
  url: string;
  /** ROM id + file id persist the reading position; without them the progress
   *  bar still tracks the session's scroll. */
  romId?: number;
  fileId?: number | undefined;
  /** Show a danger-tinted delete button at the end of the toolbar. */
  deletable?: boolean;
  /** Show a re-download button when a scraped source URL exists. */
  redownloadable?: boolean;
  /** Drive the re-download button's loading/disabled state. */
  redownloading?: boolean;
}>();

const emit = defineEmits<{
  delete: [];
  redownload: [];
}>();

const { t } = useI18n();
const { isLight } = useThemeMode();
const mdTheme = computed<"light" | "dark">(() =>
  isLight.value ? "light" : "dark",
);

// Filename for the download button: last path segment without the cache-bust
// query, decoded back to its human form (e.g. `README.md`).
const fileName = computed(() => {
  const [path = ""] = props.url.split("?");
  const last = path.substring(path.lastIndexOf("/") + 1);
  try {
    return decodeURIComponent(last) || "manual.md";
  } catch {
    return last || "manual.md";
  }
});

const scrollEl = ref<HTMLElement | null>(null);

const romIdRef = computed(() => props.romId ?? 0);
const fileIdRef = computed(() =>
  props.romId != null && props.fileId != null ? props.fileId : null,
);
const { progress, restore, onScroll } = useReadingProgress(
  romIdRef,
  fileIdRef,
  scrollEl,
);

const {
  state: content,
  isLoading: loading,
  error,
  execute: load,
} = useFetchState(
  async () => {
    const res = await fetch(props.url, { credentials: "include" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.text();
  },
  "",
  {
    immediate: false,
    // Restore scroll once MdPreview has laid the rendered Markdown out.
    onSuccess: () =>
      void nextTick(() => requestAnimationFrame(() => void restore())),
    onError: (err) => console.error("Failed to load markdown manual", err),
  },
);
const failed = computed(() => error.value !== undefined);

watch(
  () => props.url,
  () => void load(),
  { immediate: true },
);
</script>

<template>
  <div class="r-mdv">
    <div class="r-mdv__toolbar">
      <span class="r-mdv__name">{{ fileName }}</span>

      <span class="r-mdv__spacer" />

      <RButton
        :href="url"
        :download="fileName"
        variant="text"
        size="small"
        icon="mdi-download"
        :tooltip="t('common.download')"
        :aria-label="t('common.download')"
      />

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
    </div>

    <RProgressLinear
      :model-value="progress * 100"
      :height="2"
      :aria-label="t('rom.reading-progress')"
      class="r-mdv__progress"
    />

    <div ref="scrollEl" class="r-mdv__viewer" @scroll.passive="onScroll">
      <div v-if="loading" class="r-mdv__center">
        <RSpinner :size="28" />
      </div>
      <REmptyState
        v-else-if="failed"
        icon="mdi-file-alert-outline"
        :title="t('rom.manual-load-failed')"
      >
        <template #actions>
          <RButton variant="outlined" size="small" @click="load()">
            {{ t("common.try-again") }}
          </RButton>
        </template>
      </REmptyState>
      <MdPreview
        v-else
        :model-value="content"
        :theme="mdTheme"
        language="en-US"
        preview-theme="vuepress"
        code-theme="github"
        class="r-mdv__preview"
      />
    </div>
  </div>
</template>

<style scoped>
.r-mdv {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

/* Toolbar inherits the parent's bg-elevated: no separate background or
   divider so the surface reads as one continuous panel (mirrors PdfViewer). */
.r-mdv__toolbar {
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 6px 10px;
}
.r-mdv__name {
  font-size: 12px;
  color: var(--r-color-fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-mdv__spacer {
  flex: 1;
}

.r-mdv__progress {
  flex-shrink: 0;
}

.r-mdv__viewer {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.r-mdv__center {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
}

/* MdPreview paints its own surface: blend it with the surrounding
   bg-elevated container so there's no visible seam under the toolbar. */
.r-mdv__preview {
  background: transparent;
  padding: 0 16px 16px;
}
</style>
