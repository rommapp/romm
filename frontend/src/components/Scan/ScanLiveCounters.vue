<script setup lang="ts">
// ScanLiveCounters: the per-class counter chips in the /scan live header.
// `total` lags `scanned` during platform discovery, so identified counts are
// clamped to avoid counters that visually go backwards.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { RIcon, RTooltip } from "@/lib";
import type { ScanStatsEvent } from "@/stores/scanning";

const props = defineProps<{
  stats: Partial<ScanStatsEvent>;
}>();

const { t } = useI18n();

// A user with hidden entries gets null counts, since they cover the whole library.
const countsHidden = computed(() => props.stats.scanned_roms === null);

const live = computed(() => {
  const s = props.stats;
  const platformsScanned = s.scanned_platforms ?? 0;
  const romsScanned = s.scanned_roms ?? 0;
  return {
    platforms: {
      scanned: platformsScanned,
      total: s.total_platforms ?? 0,
      new: s.new_platforms ?? 0,
      identified: Math.min(s.identified_platforms ?? 0, platformsScanned),
    },
    roms: {
      scanned: romsScanned,
      total: s.total_roms ?? 0,
      new: s.new_roms ?? 0,
      identified: Math.min(s.identified_roms ?? 0, romsScanned),
    },
    firmware: { scanned: s.scanned_firmware ?? 0, new: s.new_firmware ?? 0 },
    files: { new: s.new_files ?? 0, updatedRoms: s.updated_roms ?? 0 },
  };
});
</script>

<template>
  <div class="r-scan-live__counters">
    <RTooltip
      :text="
        t('scan.platforms-scanned-with-details', {
          n_scanned_platforms: live.platforms.scanned,
          n_total_platforms: live.platforms.total,
          n_new_platforms: live.platforms.new,
          n_identified_platforms: live.platforms.identified,
        })
      "
      :disabled="countsHidden"
      location="bottom"
    >
      <template #activator="{ props: tipProps }">
        <span v-bind="tipProps" class="r-scan-live__chip">
          <RIcon icon="mdi-controller" size="14" />
          <span class="r-scan-live__chip-num">
            {{ countsHidden ? "—" : live.platforms.scanned }}
          </span>
          <span v-if="live.platforms.total" class="r-scan-live__chip-den">
            /{{ live.platforms.total }}
          </span>
        </span>
      </template>
    </RTooltip>

    <RTooltip
      :text="
        t('scan.roms-scanned-with-details', {
          n_scanned_roms: live.roms.scanned,
          n_total_roms: live.roms.total,
          n_new_roms: live.roms.new,
          n_identified_roms: live.roms.identified,
        })
      "
      :disabled="countsHidden"
      location="bottom"
    >
      <template #activator="{ props: tipProps }">
        <span v-bind="tipProps" class="r-scan-live__chip">
          <RIcon icon="mdi-disc" size="14" />
          <span class="r-scan-live__chip-num">
            {{ countsHidden ? "—" : live.roms.scanned }}
          </span>
          <span v-if="live.roms.total" class="r-scan-live__chip-den">
            /{{ live.roms.total }}
          </span>
        </span>
      </template>
    </RTooltip>

    <RTooltip
      v-if="live.firmware.scanned > 0"
      :text="
        t('scan.firmware-scanned-with-details', {
          n_scanned_firmware: live.firmware.scanned,
          n_new_firmware: live.firmware.new,
        })
      "
      location="bottom"
    >
      <template #activator="{ props: tipProps }">
        <span
          v-bind="tipProps"
          class="r-scan-live__chip r-scan-live__chip--alt"
        >
          <RIcon icon="mdi-memory" size="14" />
          <span class="r-scan-live__chip-num">
            {{ live.firmware.scanned }}
          </span>
        </span>
      </template>
    </RTooltip>
    <RTooltip
      v-if="live.files.new > 0 || live.files.updatedRoms > 0"
      :text="
        t('scan.files-scanned-with-details', {
          n_new_files: live.files.new,
          n_updated_roms: live.files.updatedRoms,
        })
      "
      location="bottom"
    >
      <template #activator="{ props: tipProps }">
        <span
          v-bind="tipProps"
          class="r-scan-live__chip r-scan-live__chip--alt"
        >
          <RIcon icon="mdi-file-plus-outline" size="14" />
          <span class="r-scan-live__chip-num">
            {{ live.files.new }}
          </span>
        </span>
      </template>
    </RTooltip>
  </div>
</template>

<style scoped>
/* Chip min-width keeps 1 → 2 → 3-digit transitions from reflowing
   neighbours; an explicit min-width also disables the flex content floor. */
.r-scan-live__counters {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  min-width: 0;
}
.r-scan-live__chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: var(--r-radius-pill);
  background: color-mix(in srgb, var(--r-color-brand-primary) 18%, transparent);
  color: var(--r-color-brand-primary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  min-width: 64px;
  flex-shrink: 0;
}
.r-scan-live__chip--alt {
  background: color-mix(
    in srgb,
    var(--r-color-status-base-success) 18%,
    transparent
  );
  color: var(--r-color-success);
}
.r-scan-live__chip-num {
  font-weight: var(--r-font-weight-semibold);
}
.r-scan-live__chip-den {
  opacity: 0.7;
}
</style>
