<script setup lang="ts">
// LiveChip: the pulsing LIVE badge on sessions someone is playing right now.
import { useI18n } from "vue-i18n";
import { RChip } from "@/lib";

withDefaults(defineProps<{ size?: "x-small" | "small" }>(), {
  size: "small",
});

const { t } = useI18n();
</script>

<template>
  <RChip
    class="r-live-chip"
    :size="size"
    variant="flat"
    color="danger"
    label
    prepend-icon="mdi-access-point"
  >
    {{ t("home.live-session-live") }}
  </RChip>
</template>

<style scoped>
.r-live-chip {
  text-transform: uppercase;
  letter-spacing: 0.06em;
  font-weight: var(--r-font-weight-bold);
}

.r-live-chip :deep(.r-icon) {
  animation: r-live-pulse 1.6s ease-in-out infinite;
}

@keyframes r-live-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}

@media (prefers-reduced-motion: reduce) {
  .r-live-chip :deep(.r-icon) {
    animation: none;
  }
}
</style>
