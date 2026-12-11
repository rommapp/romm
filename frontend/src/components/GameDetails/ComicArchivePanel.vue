<script setup lang="ts">
// ComicArchivePanel: stands in for a viewer when a manual or walkthrough is a
// comic book archive (.cbz/.cbr), offering the file to a dedicated reader app.
import { useI18n } from "vue-i18n";
import { RButton, REmptyState } from "@/lib";

const props = defineProps<{
  url: string;
  fileName: string;
  deletable?: boolean;
}>();

const emit = defineEmits<{ delete: [] }>();

const { t } = useI18n();

function download() {
  const a = document.createElement("a");
  a.href = props.url;
  a.download = props.fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
}
</script>

<template>
  <div class="r-comic">
    <REmptyState
      variant="plain"
      icon="mdi-book-open-page-variant-outline"
      :title="fileName"
      :hint="t('rom.comic-archive-hint')"
    >
      <template #actions>
        <RButton variant="flat" prepend-icon="mdi-download" @click="download">
          {{ t("common.download") }}
        </RButton>
        <RButton
          v-if="deletable"
          variant="outlined"
          color="danger"
          prepend-icon="mdi-delete-outline"
          @click="emit('delete')"
        >
          {{ t("common.delete") }}
        </RButton>
      </template>
    </REmptyState>
  </div>
</template>

<style scoped>
.r-comic {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  padding: var(--r-space-4);
}
</style>
