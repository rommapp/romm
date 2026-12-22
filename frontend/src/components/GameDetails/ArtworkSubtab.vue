<script setup lang="ts">
// ArtworkSubtab: the Media tab's Artwork panel, every art asset and video
// without a subtab of its own, each pinnable to the Overview tab. Editors of
// a ROM backed by a file also manage its media folder files here.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import ArtworkMediaFolder from "@/components/GameDetails/ArtworkMediaFolder.vue";
import MediaShelf, {
  type MediaShelfItem,
} from "@/components/GameDetails/MediaShelf.vue";
import { useCan } from "@/composables/useCan";
import { usePinnedMedia } from "@/composables/usePinnedMedia";
import { RButton, REmptyState } from "@/lib";
import { isMediaFolderType, type MediaFolderType } from "@/services/api/rom";
import type { DetailedRom } from "@/stores/roms";
import { mediaKey } from "@/utils/mediaKeys";
import { artworkSlotLabel, romArtworkItems } from "@/utils/pinnedMedia";

const props = defineProps<{ rom: DetailedRom; suspended?: boolean }>();

const { t } = useI18n();
const { isPinned, togglePin } = usePinnedMedia(() => props.rom);

const canEditRom = useCan("rom.edit");

// Folder files are named after the ROM's file, so a ROM without one has none.
const editsMediaFolder = computed(
  () =>
    canEditRom.value && !props.rom.is_physical && !props.rom.is_metadata_only,
);

const yourSlots = computed(
  () =>
    new Set(
      (props.rom.resolved_artwork ?? [])
        .filter((a) => a.is_override)
        .map((a) => a.slot),
    ),
);

function folderType(item: MediaShelfItem): MediaFolderType | null {
  const slot = item.key.slice(mediaKey.artwork("").length);
  return item.key === mediaKey.artwork(slot) && isMediaFolderType(slot)
    ? slot
    : null;
}

const artwork = computed(() =>
  romArtworkItems(props.rom).map((item) => {
    const type = folderType(item);
    return editsMediaFolder.value && type && yourSlots.value.has(type)
      ? { ...item, badge: t("rom.media-source-custom") }
      : item;
  }),
);

const folder = ref<InstanceType<typeof ArtworkMediaFolder> | null>(null);
const busyType = computed(() => folder.value?.busyType ?? null);

// Replace, and remove for your own file, on each slot a media folder file can fill.
const folderActions = computed(() => {
  const actions = new Map<
    string,
    { icon: string; label: string; loading: boolean; run: () => void }[]
  >();
  for (const item of artwork.value) {
    const type = folderType(item);
    if (!type) continue;
    const label = artworkSlotLabel(type);
    actions.set(item.key, [
      {
        icon: "mdi-swap-horizontal",
        label: t("rom.media-replace", { type: label }),
        loading: busyType.value === type,
        run: () => folder.value?.replace(type),
      },
      ...(yourSlots.value.has(type)
        ? [
            {
              icon: "mdi-delete-outline",
              label: t("rom.media-remove", { type: label }),
              loading: false,
              run: () => void folder.value?.remove(type),
            },
          ]
        : []),
    ]);
  }
  return actions;
});
</script>

<template>
  <div class="r-art">
    <REmptyState
      v-if="artwork.length === 0"
      icon="mdi-image-off-outline"
      :title="t('rom.artwork-empty')"
    />

    <MediaShelf
      v-else
      :items="artwork"
      captions
      :suspended="suspended"
      :is-pinned="isPinned"
      @toggle-pin="togglePin"
    >
      <template v-if="editsMediaFolder" #actions="{ item }">
        <RButton
          v-for="action in folderActions.get(item.key) ?? []"
          :key="action.icon"
          :icon="action.icon"
          size="small"
          variant="flat"
          class="r-art__action"
          :loading="action.loading"
          :disabled="busyType !== null"
          :aria-label="action.label"
          :tooltip="action.label"
          @click="action.run"
        />
      </template>
    </MediaShelf>

    <ArtworkMediaFolder v-if="editsMediaFolder" ref="folder" :rom="rom" />
  </div>
</template>

<style scoped>
.r-art {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--r-color-border-strong) transparent;
  padding-right: 4px;
}

/* Sits on artwork, so it needs the fixed overlay scrim to stay legible. */
.r-button.r-art__action {
  background: var(--r-color-overlay-scrim-strong);
  color: var(--r-color-overlay-fg);
}
</style>
