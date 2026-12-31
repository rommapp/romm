<script setup lang="ts">
import { useI18n } from "vue-i18n";
import { playTimeLabel } from "@/app/utils/playTime";
import { RTooltip } from "@/lib";

export type VersionPlaytime = { id: number; label: string; ms: number };

withDefaults(
  defineProps<{ versions: VersionPlaytime[]; openOnTap?: boolean }>(),
  { openOnTap: false },
);

const { locale } = useI18n();
</script>

<template>
  <RTooltip
    activator="parent"
    location="top"
    max-width="min(80vw, 480px)"
    :open-on-tap="openOnTap"
  >
    <div class="playtime-breakdown">
      <template v-for="version in versions" :key="version.id">
        <span>{{ version.label }}</span>
        <span class="playtime-breakdown__time">{{
          playTimeLabel(version.ms, locale)
        }}</span>
      </template>
    </div>
  </RTooltip>
</template>

<style scoped>
.playtime-breakdown {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: var(--r-space-1) var(--r-space-4);
}
.playtime-breakdown__time {
  text-align: end;
  font-variant-numeric: tabular-nums;
}
</style>
