<script setup lang="ts">
// DocsLink: the (?) icon that opens a docs page, where (i) explains in place.
// It is a link, so it can't go inside a button, tab or toggle row.
import { useI18n } from "vue-i18n";
import { type DocsTopic, docsUrl } from "@/app/utils/docsLinks";
import { RButton } from "@/lib";

defineProps<{
  docs: DocsTopic;
  /** What the docs are about, as shown on screen: names the link. */
  topic: string;
  /** In a dialog's header: matches the size and shape of its Close button. */
  dialog?: boolean;
}>();

const { t } = useI18n();
</script>

<template>
  <RButton
    class="docs-link"
    :class="{ 'docs-link--dialog': dialog }"
    variant="text"
    :color="dialog ? 'var(--r-color-fg-secondary)' : 'var(--r-color-fg-muted)'"
    size="x-small"
    :rounded="dialog ? '6px' : 'circle'"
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
  /* Centres the icon on inline text; `middle` sits visibly low. */
  vertical-align: -2px;
  /* Taller than the small headings it sits in, which must not grow. */
  margin-block: -6px;
}
.docs-link.docs-link--dialog {
  --r-button-rest-h: 28px;
  margin-block: 0;
}

/* The hit area grows on touch layouts without moving the heading. */
html[data-bp~="sm-and-down"] .docs-link::after {
  content: "";
  position: absolute;
  inset: calc((100% - var(--r-touch-target)) / 2);
}
</style>
