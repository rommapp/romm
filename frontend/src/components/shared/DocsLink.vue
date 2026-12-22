<script setup lang="ts">
// DocsLink: the (?) icon that opens the docs page for the control it sits
// beside. An (i) icon explains in place instead, so the two never mix.
// It is a link, so it can't go inside a button, tab or toggle row.
import { useI18n } from "vue-i18n";
import { RButton } from "@/lib";
import { type DocsTopic, docsUrl } from "@/utils/docsLinks";

defineProps<{
  docs: DocsTopic;
  /** What the docs are about, as shown on screen: names the link. */
  topic: string;
}>();

const { t } = useI18n();
</script>

<template>
  <RButton
    class="docs-link"
    variant="text"
    color="var(--r-color-fg-muted)"
    size="x-small"
    rounded="circle"
    icon="mdi-help-circle-outline"
    :href="docsUrl(docs)"
    target="_blank"
    rel="noopener noreferrer"
    :aria-label="t('common.open-docs-for', { topic })"
    :tooltip="t('common.open-docs-for', { topic })"
  />
</template>

<style scoped>
.docs-link {
  --r-button-icon-size: 16px;
  flex-shrink: 0;
  vertical-align: middle;
  /* Taller than the small headings it sits in, which must not grow. */
  margin-block: -6px;
}

/* The hit area grows on touch layouts without moving the heading. */
html[data-bp~="sm-and-down"] .docs-link::after {
  content: "";
  position: absolute;
  inset: calc((100% - var(--r-touch-target)) / 2);
}
</style>
