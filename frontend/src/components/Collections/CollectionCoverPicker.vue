<script setup lang="ts">
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import CollectionMosaic from "@/components/Collections/CollectionMosaic.vue";
import { RButton, RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    coverSrc?: string | null;
    mosaicCovers?: string[];
    alt?: string;
    disabled?: boolean;
  }>(),
  {
    coverSrc: null,
    mosaicCovers: () => [],
    alt: "",
    disabled: false,
  },
);

const emit = defineEmits<{
  search: [];
  upload: [File];
  remove: [];
}>();

const { t } = useI18n();
const fileInputRef = ref<HTMLInputElement | null>(null);

function triggerFileInput() {
  fileInputRef.value?.click();
}

function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  emit("upload", file);
  input.value = "";
}
</script>

<template>
  <section class="r-coll-cover-picker__section">
    <header class="r-section-head">
      <RIcon icon="mdi-image-outline" size="14" />
      <span>{{ t("collection.cover") }}</span>
    </header>
    <div class="r-coll-cover-picker__cover">
      <div class="r-coll-cover-picker__cover-preview">
        <img
          v-if="props.coverSrc"
          :src="props.coverSrc"
          :alt="props.alt || t('collection.cover')"
          class="r-coll-cover-picker__cover-img"
        />
        <CollectionMosaic
          v-else
          :covers="props.mosaicCovers"
          aspect-ratio="140 / 188"
        />
      </div>
      <div v-if="!props.disabled" class="r-coll-cover-picker__cover-actions">
        <RButton
          icon="mdi-image-search-outline"
          variant="outlined"
          density="compact"
          :aria-label="t('rom.search-cover')"
          :tooltip="t('rom.search-cover')"
          @click="emit('search')"
        />
        <RButton
          icon="mdi-pencil"
          variant="outlined"
          density="compact"
          :aria-label="t('rom.upload-cover')"
          :tooltip="t('rom.upload-cover')"
          @click="triggerFileInput"
        />
        <RButton
          icon="mdi-delete"
          variant="outlined"
          density="compact"
          color="danger"
          :aria-label="t('common.remove')"
          :tooltip="t('common.remove')"
          @click="emit('remove')"
        />
        <input
          ref="fileInputRef"
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif,image/jxl"
          class="r-coll-cover-picker__file"
          :aria-label="t('rom.upload-cover')"
          :disabled="props.disabled"
          @change="onFilePicked"
        />
      </div>
    </div>
  </section>
</template>

<style scoped>
.r-coll-cover-picker__cover {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 14px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
}

.r-coll-cover-picker__cover-preview {
  width: 140px;
  height: 188px;
  flex-shrink: 0;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-surface);
}

.r-coll-cover-picker__cover-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.r-coll-cover-picker__cover-actions {
  display: flex;
  gap: 4px;
}

.r-coll-cover-picker__file {
  position: absolute;
  width: 0;
  height: 0;
  opacity: 0;
  pointer-events: none;
}
</style>
