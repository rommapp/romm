<script setup lang="ts">
// DocsTabNav: an underlined RTabNav whose trailing DocsLink follows the
// selected tab. The link sits outside the tablist, which may only hold tabs.
import { computed } from "vue";
import DocsLink from "@/components/shared/DocsLink.vue";
import { RTabNav, type RTabNavItem } from "@/lib";
import type { DocsTopic } from "@/utils/docsLinks";

const props = defineProps<{
  items: RTabNavItem[];
  /** The docs topic of each tab that has one, by tab id. */
  docs: Partial<Record<string, DocsTopic>>;
}>();

const model = defineModel<string>({ required: true });

const topic = computed(() => props.docs[model.value]);
const label = computed(
  () => props.items.find((item) => item.id === model.value)?.label ?? "",
);
</script>

<template>
  <div class="docs-tab-nav">
    <RTabNav v-model="model" :items="items" class="docs-tab-nav__tabs" />
    <div class="docs-tab-nav__link">
      <DocsLink v-if="topic" :docs="topic" :topic="label" />
    </div>
  </div>
</template>

<style scoped>
.docs-tab-nav {
  display: flex;
  min-width: 0;
}
.docs-tab-nav__tabs {
  flex: 1;
}
/* Keeps its width on a tab without docs, and carries on the tabs' underline. */
.docs-tab-nav__link {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  width: 32px;
  border-bottom: 1px solid var(--r-color-border-strong);
}
</style>
