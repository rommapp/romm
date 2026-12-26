<script setup lang="ts">
// ProviderGrid: Metadata-tab grid showing every configured provider.
// Linked providers come first, unlinked ones follow in a muted row so
// users can see what's missing. Card visuals are owned by ProviderCard.
import { computed } from "vue";
import ProviderCard from "@/app/games/_rom/details/tabs/metadata/ProviderCard.vue";
import {
  PROVIDERS,
  providerId,
  providerRating,
} from "@/app/games/_rom/details/tabs/shared/providers";
import type { DetailedRom } from "@/app/stores/roms";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ rom: DetailedRom }>();

type Entry = {
  name: string;
  accent: string;
  logo: string | null;
  id: string | number | null;
  href: string | null;
  rating: string | null;
};

const entries = computed<Entry[]>(() => {
  const all = PROVIDERS.map<Entry>((p) => {
    const id = providerId(props.rom, p);
    return {
      name: p.name,
      accent: p.color,
      logo: p.logo,
      id,
      href: id !== null && p.url ? p.url(id, props.rom) : null,
      rating: providerRating(props.rom, p),
    };
  });
  // Linked first; the cards know how to dim themselves when unlinked.
  return all.sort((a, b) => Number(b.id !== null) - Number(a.id !== null));
});
</script>

<template>
  <div class="provider-grid">
    <ProviderCard
      v-for="e in entries"
      :id="e.id"
      :key="e.name"
      :name="e.name"
      :accent="e.accent"
      :logo="e.logo"
      :href="e.href"
      :rating="e.rating"
    />
  </div>
</template>

<style scoped>
.provider-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 10px;
}
</style>
