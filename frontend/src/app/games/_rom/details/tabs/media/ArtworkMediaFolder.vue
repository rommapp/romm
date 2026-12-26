<script setup lang="ts">
// ArtworkMediaFolder: a drop tile for each artwork slot nothing fills yet, and
// the replace and remove the Artwork shelf offers on a slot's art. Files land in
// the platform's media folders and win over scraped art.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useConfirm } from "@/app/composables/useConfirm";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { artworkSlotLabel } from "@/app/game-media/pinnedMedia";
import romApi, {
  MEDIA_FOLDER_TYPES,
  type MediaFolderType,
} from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";
import { errorMessage } from "@/app/utils/errorMessage";
import { RDropzone } from "@/lib";

const props = defineProps<{ rom: DetailedRom }>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { syncCachedRom } = useRomSync();

const emptySlots = computed(() => {
  const filled = new Set((props.rom.resolved_artwork ?? []).map((a) => a.slot));
  return MEDIA_FOLDER_TYPES.filter((type) => !filled.has(type)).map((type) => ({
    type,
    label: artworkSlotLabel(type),
  }));
});

const busyType = ref<MediaFolderType | null>(null);

function acceptFor(type: MediaFolderType) {
  return type === "video" ? "video/*" : "image/*";
}

const fileInput = ref<HTMLInputElement | null>(null);
const replacing = ref<MediaFolderType | null>(null);

function replace(type: MediaFolderType) {
  replacing.value = type;
  // Let `accept` follow the type before the picker opens.
  queueMicrotask(() => fileInput.value?.click());
}

function onReplacePicked(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  const type = replacing.value;
  input.value = "";
  if (file && type) void upload(type, file);
}

async function upload(type: MediaFolderType, file: File) {
  await runEdit(
    type,
    () => romApi.uploadRomMedia({ romId: props.rom.id, mediaType: type, file }),
    "rom.media-uploaded",
    "rom.media-upload-failed",
  );
}

async function remove(type: MediaFolderType) {
  const label = artworkSlotLabel(type);
  const ok = await confirm({
    title: t("rom.media-remove-title", { type: label }),
    body: t("rom.media-remove-body"),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  await runEdit(
    type,
    () => romApi.removeRomMedia({ romId: props.rom.id, mediaType: type }),
    "rom.media-removed",
    "rom.media-remove-failed",
  );
}

async function runEdit(
  type: MediaFolderType,
  edit: () => Promise<{ data: DetailedRom }>,
  successKey: string,
  failureKey: string,
) {
  const label = artworkSlotLabel(type);
  busyType.value = type;
  try {
    const { data } = await edit();
    syncCachedRom(data);
    snackbar.success(t(successKey, { type: label }), {
      icon: "mdi-check-bold",
    });
  } catch (error) {
    snackbar.error(t(failureKey, { type: label, error: errorMessage(error) }), {
      icon: "mdi-close-circle",
    });
  } finally {
    busyType.value = null;
  }
}

defineExpose({ replace, remove, busyType });
</script>

<template>
  <section
    v-if="emptySlots.length > 0"
    class="r-media-folder"
    :aria-labelledby="`media-folder-${rom.id}`"
  >
    <header class="r-media-folder__head">
      <h3 :id="`media-folder-${rom.id}`" class="r-media-folder__title">
        {{ t("rom.media-folder") }}
      </h3>
      <p class="r-media-folder__hint">{{ t("rom.media-folder-hint") }}</p>
    </header>

    <div class="r-media-folder__slots">
      <RDropzone
        v-for="slot in emptySlots"
        :key="slot.type"
        compact
        fill
        :title="slot.label"
        :accept="acceptFor(slot.type)"
        :input-label="t('rom.media-upload', { type: slot.label })"
        :disabled="busyType !== null"
        @files="(files) => upload(slot.type, files[0]!)"
      />
    </div>
  </section>

  <input
    ref="fileInput"
    type="file"
    :accept="replacing ? acceptFor(replacing) : undefined"
    :aria-label="t('rom.media-folder')"
    class="r-media-folder__file"
    tabindex="-1"
    @change="onReplacePicked"
  />
</template>

<style scoped>
.r-media-folder {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  margin-top: var(--r-space-6);
}

.r-media-folder__head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.r-media-folder__title {
  margin: 0;
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
}

.r-media-folder__hint {
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-media-folder__slots {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(12.5rem, 1fr));
  gap: var(--r-space-3);
}

.r-media-folder__file {
  position: absolute;
  width: 0;
  height: 0;
  opacity: 0;
  pointer-events: none;
}
</style>
