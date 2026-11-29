<script setup lang="ts">
// Search: global ROM search. Thin orchestrator: clears any prior
// gallery scope, kicks the initial fetch, and fills the shell's
// `#header` slot with a PageHeader. Everything else lives in
// `GalleryShell`.
import { storeToRefs } from "pinia";
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute } from "vue-router";
import GalleryShell from "@/components/Gallery/GalleryShell.vue";
import PageHeader from "@/components/shared/PageHeader.vue";
import { RTag } from "@/lib";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";

const { t } = useI18n();
const route = useRoute();
const platformsStore = storePlatforms();
const galleryRoms = storeGalleryRoms();
const { total, initialFetching } = storeToRefs(galleryRoms);

const initialSearch = ref(false);
const shellRef = ref<InstanceType<typeof GalleryShell> | null>(null);
let left = false;
onBeforeUnmount(() => {
  left = true;
});

onMounted(async () => {
  // Global search: drop ALL gallery scoping from previous views, then
  // flag the gallery as "currently in a search context" so the store's
  // `onGalleryView` getter resolves true and `groupByMetaId` honours
  // the user's `groupRoms` preference. Without this the search results
  // never collapse siblings, even with grouping enabled.
  //
  // Bootstrap metadata only; both grid and list mode hydrate rows via
  // the per-position fetch path (grid: shell viewport-sync; list:
  // GameListRow's onMounted). No big initial batch.
  galleryRoms.resetGallery();
  galleryRoms.currentSearch = true;
  // A link's platforms apply only once the list is in, so fetching sooner
  // would search the whole library first. A failed load searches without them.
  if (route.query.platforms && platformsStore.allPlatforms.length === 0) {
    await platformsStore.fetchPlatforms().catch(() => {});
    await nextTick();
    if (left) return;
  }
  // A no-op when applying the platforms has already started the fetch.
  await galleryRoms.fetchInitialMetadata();
  initialSearch.value = true;
  await nextTick();
  shellRef.value?.applyRestoredScroll();
});
</script>

<template>
  <GalleryShell
    ref="shellRef"
    :has-header="true"
    :search-placeholder="t('rom.search-placeholder')"
    autofocus-search
    :empty-message="t('rom.no-games-match')"
    empty-icon="mdi-magnify-close"
    :skeleton-row-count="4"
    :default-order-by="null"
  >
    <!-- HEADER (Section 1): title + result-count chip. The shell
         auto-measures this slot; no need to declare a height. -->
    <template #header>
      <PageHeader :title="t('common.search')">
        <template #count>
          <RTag v-if="initialSearch && !initialFetching" :text="total" />
        </template>
      </PageHeader>
    </template>
  </GalleryShell>
</template>
