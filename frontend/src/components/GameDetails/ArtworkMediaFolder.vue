<script setup lang="ts">
// ArtworkMediaFolder: upload, replace or remove the file in the platform's
// media folders that supplies each artwork slot. A folder file wins over
// scraped art, and removing it lets the scraped art show again.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { RomMediaType } from "@/__generated__";
import { useConfirm } from "@/composables/useConfirm";
import { useRomSync } from "@/composables/useRomSync";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RList, RListItem } from "@/lib";
import romApi from "@/services/api/rom";
import type { DetailedRom } from "@/stores/roms";
import { errorMessage } from "@/utils/errorMessage";
import { artworkSlotLabel } from "@/utils/pinnedMedia";

const props = defineProps<{ rom: DetailedRom }>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { syncCachedRom } = useRomSync();

const MEDIA_TYPES: readonly RomMediaType[] = [
  "box2d",
  "box2d_back",
  "box2d_side",
  "box3d",
  "physical",
  "title_screen",
  "fanart",
  "logo",
  "marquee",
  "bezel",
  "miximage",
  "miximage_v2",
  "video",
];

const rows = computed(() =>
  MEDIA_TYPES.map((type) => {
    const entry = props.rom.resolved_artwork?.find((a) => a.slot === type);
    const state = entry?.is_override ? "custom" : entry ? "scraped" : "none";
    const label = artworkSlotLabel(type);
    return {
      type,
      label,
      state,
      uploadLabel: t(
        state === "custom" ? "rom.media-replace" : "rom.media-upload",
        { type: label },
      ),
      removeLabel: t("rom.media-remove", { type: label }),
    };
  }),
);

const fileInput = ref<HTMLInputElement | null>(null);
const pendingType = ref<RomMediaType | null>(null);
const busyType = ref<RomMediaType | null>(null);

const accept = computed(() =>
  pendingType.value === "video" ? "video/*" : "image/*",
);

function pick(type: RomMediaType) {
  pendingType.value = type;
  // Let `accept` follow the type before the picker opens.
  queueMicrotask(() => fileInput.value?.click());
}

async function onFileChosen(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  const type = pendingType.value;
  input.value = "";
  if (!file || !type) return;
  const label = artworkSlotLabel(type);
  busyType.value = type;
  try {
    const { data } = await romApi.uploadRomMedia({
      romId: props.rom.id,
      mediaType: type,
      file,
    });
    syncCachedRom(data);
    snackbar.success(t("rom.media-uploaded", { type: label }), {
      icon: "mdi-check-bold",
    });
  } catch (error) {
    snackbar.error(
      t("rom.media-upload-failed", { type: label, error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    busyType.value = null;
  }
}

async function remove(type: RomMediaType) {
  const label = artworkSlotLabel(type);
  const ok = await confirm({
    title: t("rom.media-remove-title", { type: label }),
    body: t("rom.media-remove-body"),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  busyType.value = type;
  try {
    const { data } = await romApi.removeRomMedia({
      romId: props.rom.id,
      mediaType: type,
    });
    syncCachedRom(data);
    snackbar.success(t("rom.media-removed", { type: label }), {
      icon: "mdi-check-bold",
    });
  } catch (error) {
    snackbar.error(
      t("rom.media-remove-failed", { type: label, error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    busyType.value = null;
  }
}
</script>

<template>
  <section class="r-media-folder" :aria-labelledby="`media-folder-${rom.id}`">
    <h3 :id="`media-folder-${rom.id}`" class="r-media-folder__title">
      {{ t("rom.media-folder") }}
    </h3>
    <p class="r-media-folder__hint">{{ t("rom.media-folder-hint") }}</p>

    <RList density="compact">
      <RListItem
        v-for="row in rows"
        :key="row.type"
        :title="row.label"
        :subtitle="t(`rom.media-source-${row.state}`)"
      >
        <template #append>
          <div class="r-media-folder__actions">
            <RButton
              :icon="
                row.state === 'custom' ? 'mdi-swap-horizontal' : 'mdi-upload'
              "
              variant="text"
              density="compact"
              :loading="busyType === row.type"
              :disabled="busyType !== null"
              :tooltip="row.uploadLabel"
              :aria-label="row.uploadLabel"
              @click="pick(row.type)"
            />
            <RButton
              v-if="row.state === 'custom'"
              icon="mdi-delete"
              variant="text"
              density="compact"
              color="danger"
              :disabled="busyType !== null"
              :tooltip="row.removeLabel"
              :aria-label="row.removeLabel"
              @click="remove(row.type)"
            />
          </div>
        </template>
      </RListItem>
    </RList>

    <input
      ref="fileInput"
      type="file"
      :accept="accept"
      :aria-label="t('rom.media-folder')"
      class="r-media-folder__file"
      tabindex="-1"
      @change="onFileChosen"
    />
  </section>
</template>

<style scoped>
.r-media-folder {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  margin-top: var(--r-space-6);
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

.r-media-folder__actions {
  display: flex;
  gap: var(--r-space-1);
}

.r-media-folder__file {
  position: absolute;
  width: 0;
  height: 0;
  opacity: 0;
  pointer-events: none;
}
</style>
