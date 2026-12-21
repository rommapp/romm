<script setup lang="ts">
// ArtworkSubtab: the Media tab's Artwork panel, every art asset and video
// without a subtab of its own, each pinnable to the Overview tab. Editors of
// a ROM backed by a file also manage its media folder files here.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import ArtworkMediaFolder from "@/components/GameDetails/ArtworkMediaFolder.vue";
import MediaShelf from "@/components/GameDetails/MediaShelf.vue";
import { useCan } from "@/composables/useCan";
import { usePinnedMedia } from "@/composables/usePinnedMedia";
import { REmptyState } from "@/lib";
import type { DetailedRom } from "@/stores/roms";
import { romArtworkItems } from "@/utils/pinnedMedia";

const props = defineProps<{ rom: DetailedRom; suspended?: boolean }>();

const { t } = useI18n();
const { isPinned, togglePin } = usePinnedMedia(() => props.rom);

const canEditRom = useCan("rom.edit");

const artwork = computed(() => romArtworkItems(props.rom));
// Folder files are named after the ROM's file, so a ROM without one has none.
const hasMediaFolder = computed(
  () => !props.rom.is_physical && !props.rom.is_metadata_only,
);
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
    />

    <ArtworkMediaFolder v-if="canEditRom && hasMediaFolder" :rom="rom" />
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
</style>
