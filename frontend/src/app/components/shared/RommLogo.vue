<script setup lang="ts">
// A plain <img>: RImage fades on every src change, which blinks the logo out
// while an accent is being dragged.
import { themedArt } from "@/app/utils/themedArt";

interface Props {
  /** The round mark, or the "RomM" lettering. */
  variant?: "logo" | "wordmark";
  width: number;
  alt?: string;
}
withDefaults(defineProps<Props>(), { variant: "logo", alt: "RomM" });
</script>

<template>
  <img
    class="romm-logo"
    :src="themedArt[variant]"
    :alt="alt"
    :style="{ width: `${width}px` }"
  />
</template>

<style scoped>
.romm-logo {
  display: block;
}
</style>
