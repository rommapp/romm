<script setup lang="ts">
// Prefers the blob cache filled by `prefetchPlatformIcons(...)` (zero
// network), then the shipped icon, then the default.
import { computed, ref, watch } from "vue";
import {
  getCachedPlatformIcon,
  invalidatePlatformIcon,
} from "@/app/composables/usePlatformIconCache";
import {
  DEFAULT_PLATFORM_ICON,
  platformIconSlug,
  platformIconUrl,
} from "@/app/utils/platformIcons";
import { RImage } from "@/lib";

interface Props {
  slug: string;
  /** Folder name, whose shipped icon wins over the one for `slug`. */
  fsSlug?: string | undefined;
  name?: string;
  size?: number;
}
const props = withDefaults(defineProps<Props>(), {
  fsSlug: undefined,
  name: "",
  size: 40,
});

// Callers sometimes hand us an undefined slug (e.g. VSelect's `#selection`
// slot while the model value matches no item).
const iconSlug = computed(() => platformIconSlug(props.slug, props.fsSlug));
const cached = computed(() => getCachedPlatformIcon(iconSlug.value));
const failed = ref(false);

watch(iconSlug, () => {
  failed.value = false;
});

const src = computed<string>(() => {
  if (failed.value) return DEFAULT_PLATFORM_ICON;
  return cached.value ?? platformIconUrl(iconSlug.value);
});

function onError() {
  // A blob that fails to decode is dropped so the shipped URL gets a turn.
  if (cached.value) invalidatePlatformIcon(iconSlug.value);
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
