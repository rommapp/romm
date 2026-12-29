<script setup lang="ts">
// A save or state's own facts: newest-in-its-group tag, emulator tag and file
// size, in one wrapping row. The owner's marks live in <AssetLabels> and
// <AssetFavoriteMark>.
import { useI18n } from "vue-i18n";
import { useStreamingStore } from "@/app/islands/streaming/store";
import { formatBytes } from "@/app/utils";
import { coreOf, type Asset } from "@/app/utils/assets";
import { RTag } from "@/lib";

defineOptions({ inheritAttrs: false });

withDefaults(
  defineProps<{
    asset: Asset;
    /** Newest of several versions in its slot or core. */
    latest?: boolean;
    /** Off for saves, which load in any core, and where the emulator is
     *  already the group's title. */
    showEmulator?: boolean;
  }>(),
  { latest: false, showEmulator: true },
);

const { t } = useI18n();
const { emulatorLabel } = useStreamingStore();
</script>

<template>
  <span class="r-asset-chips" v-bind="$attrs">
    <RTag
      v-if="latest"
      tone="brand"
      size="x-small"
      :text="t('play.latest-version')"
    />
    <RTag
      v-if="showEmulator && coreOf(asset)"
      tone="warning"
      size="x-small"
      :text="emulatorLabel(coreOf(asset))"
    />
    <span class="r-asset-chips__size">
      {{ formatBytes(asset.file_size_bytes) }}
    </span>
  </span>
</template>

<style scoped>
.r-asset-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}
.r-asset-chips__size {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-pill);
  font-size: 10px;
  color: var(--r-color-fg-secondary);
}
</style>
