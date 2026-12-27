<script setup lang="ts">
// GameMetricsSections: the three per-user metric editors (completion,
// rating, difficulty) stacked as sections under a "Your progress"
// header. Mounted inside the Status button's mobile sheet (see
// GameActionButton `withMetrics`) so phones edit scores there instead of
// via the desktop ribbon pills. Writes via useGameActions.setScore.
import { toRef } from "vue";
import { useI18n } from "vue-i18n";
import MetricSection from "@/app/components/GameActions/MetricSection.vue";
import { METRICS } from "@/app/components/GameActions/metrics";
import { useGameActions } from "@/app/composables/useGameActions";
import type { SimpleRom } from "@/app/stores/roms";
import { RDivider } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();

const props = defineProps<{ rom: SimpleRom }>();

const romRef = toRef(props, "rom");
const actions = useGameActions(() => romRef.value);
</script>

<template>
  <div class="game-metrics">
    <p class="game-metrics__title">{{ t("rom.your-progress") }}</p>
    <template v-for="(m, i) in METRICS" :key="m.field">
      <RDivider v-if="i > 0" />
      <MetricSection
        :kind="m.kind"
        :value="rom.rom_user?.[m.field] ?? 0"
        :label="t(m.labelKey)"
        :icon-full="m.iconFull"
        :icon-empty="m.iconEmpty"
        :accent="m.accent"
        :step="m.step"
        @update:value="(v) => actions.setScore(m.field, v)"
      />
    </template>
  </div>
</template>

<style scoped>
.game-metrics {
  display: flex;
  flex-direction: column;
}
.game-metrics__title {
  margin: 0;
  padding: 8px 14px 2px;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--r-color-fg-muted);
}
</style>
