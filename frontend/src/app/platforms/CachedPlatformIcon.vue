<script setup lang="ts">
// Prefers the blob cache filled by `prefetchPlatformIcons(...)` (zero
// network), then the shipped icon, then `default.ico`.
import { computed, ref, watch } from "vue";
import {
  DEFAULT_PLATFORM_ICON,
  platformIconUrl,
} from "@/app/platforms/platformIcons";
import {
  getCachedPlatformIcon,
  invalidatePlatformIcon,
} from "@/app/platforms/usePlatformIconCache";
import { RImage } from "@/lib";

interface Props {
  slug: string;
  name?: string;
  size?: number;
}
const props = withDefaults(defineProps<Props>(), { name: "", size: 40 });

// Callers sometimes hand us an undefined slug (e.g. VSelect's `#selection`
// slot while the model value matches no item).
const cached = computed(() =>
  props.slug ? getCachedPlatformIcon(props.slug) : undefined,
);
const failed = ref(false);

watch(
  () => props.slug,
  () => {
    failed.value = false;
  },
);

const src = computed<string>(() => {
  if (failed.value) return DEFAULT_PLATFORM_ICON;
  return cached.value ?? platformIconUrl(props.slug);
});

function onError() {
  // A blob that fails to decode is dropped so the shipped URL gets a turn.
  if (cached.value) invalidatePlatformIcon(props.slug);
  else failed.value = true;
}
</script>

<template>
  <RImage
    :src="src"
    :alt="name || slug"
    :title="name || slug"
    :width="size"
    :height="size"
    contain
    class="r-cached-platform-icon"
    @error="onError"
  />
</template>

<style scoped>
.r-cached-platform-icon {
  object-fit: contain;
  display: block;
  flex-shrink: 0;
}
</style>
