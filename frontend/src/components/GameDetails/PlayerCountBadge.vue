<script setup lang="ts">
// PlayerCountBadge: renders `metadatum.player_count` as a single
// semantic badge. The icon swaps with the maximum number of players
// the string mentions:
//   1            → mdi-account-outline       ("Single player")
//   2            → mdi-account-multiple-outline
//   3–4          → mdi-account-group-outline
//   5+           → mdi-account-multiple-plus-outline
// The string the API returns is free-form (the providers feed it as
// a bare number, a range, or a sentence: "1", "1-4", "Up to 4
// players", "Single Player", "Massively Multiplayer" …). We pull
// the largest integer out as the signal and fall back to a generic
// group icon when no digit is parseable, so non-numeric descriptors
// still render with an appropriate "more than one person" affordance.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { RIcon } from "@/lib";
import { searchLocation } from "@/utils/searchLocation";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ value: string }>();

const { t } = useI18n();

const maxPlayers = computed<number | null>(() => {
  const matches = props.value.match(/\d+/g);
  if (!matches) return null;
  return Math.max(...matches.map(Number));
});

const icon = computed(() => {
  const n = maxPlayers.value;
  if (n === null) return "mdi-account-group-outline";
  if (n <= 1) return "mdi-account-outline";
  if (n === 2) return "mdi-account-multiple-outline";
  if (n <= 4) return "mdi-account-group-outline";
  return "mdi-account-multiple-plus-outline";
});

const label = computed(() => {
  const n = maxPlayers.value;
  if (n === 1) return t("rom.single-player");
  if (n !== null && n > 1) return t("rom.players-n", { n: props.value });
  return props.value;
});
</script>

<template>
  <!-- The player count filter is an exact match, so pass the stored string as-is. -->
  <router-link class="player-count" :to="searchLocation('playerCounts', value)">
    <RIcon :icon="icon" size="16" class="player-count__icon" />
    <span class="player-count__label">{{ label }}</span>
  </router-link>
</template>

<style scoped>
.player-count {
  display: inline-flex;
  text-decoration: none;
  align-items: center;
  gap: 8px;
  padding-block: 5px;
  padding-inline: 10px 12px;
  background: var(--r-color-surface);
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-pill);
  font-size: 12px;
  color: var(--r-color-fg-secondary);
  transition:
    color var(--r-motion-fast) var(--r-motion-ease-out),
    border-color var(--r-motion-fast) var(--r-motion-ease-out),
    background var(--r-motion-fast) var(--r-motion-ease-out);
}
.player-count:hover {
  color: var(--r-color-fg);
  border-color: var(--r-color-brand-primary);
  background: var(--r-color-surface-hover);
}
.player-count__icon {
  color: var(--r-color-brand-primary);
}
.player-count__label {
  font-weight: var(--r-font-weight-semibold);
  letter-spacing: 0.01em;
}
</style>
