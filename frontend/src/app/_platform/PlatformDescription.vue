<script lang="ts">
// Outlives the component: the gallery restores its scroll offset on return,
// which only lands on the same games if the header has its old height.
const expandedPlatforms = reactive(new Set<number>());
</script>

<script setup lang="ts">
// PlatformDescription: a platform's Markdown description in its header.
// Long text is clipped behind a "Show more" toggle so the games stay in reach.
import { useElementSize } from "@vueuse/core";
import { computed, reactive, ref, useId } from "vue";
import { useI18n } from "vue-i18n";
import { AsyncMdPreview as MdPreview } from "@/app/components/shared/asyncMarkdown";
import { useThemeMode } from "@/app/composables/useThemeMode";
import { RButton } from "@/lib";

const props = defineProps<{ platformId: number; content: string }>();

const COLLAPSED_HEIGHT_PX = 120;

const { t } = useI18n();
const { isLight } = useThemeMode();
const mdTheme = computed<"light" | "dark">(() =>
  isLight.value ? "light" : "dark",
);

const bodyId = useId();
const clipEl = ref<HTMLElement | null>(null);
const contentEl = ref<HTMLElement | null>(null);
const { height } = useElementSize(contentEl);

const expanded = computed({
  get: () => expandedPlatforms.has(props.platformId),
  set: (open) => {
    if (open) expandedPlatforms.add(props.platformId);
    else expandedPlatforms.delete(props.platformId);
  },
});
const overflows = computed(() => height.value > COLLAPSED_HEIGHT_PX);
const clipped = computed(() => overflows.value && !expanded.value);

// A focused link below the fold would stay hidden, so expand the text.
function revealFocused(event: FocusEvent) {
  if (!clipped.value || !clipEl.value) return;
  const target = event.target as HTMLElement;
  const fold = clipEl.value.getBoundingClientRect().bottom;
  if (target.getBoundingClientRect().bottom > fold) expanded.value = true;
}
</script>

<template>
  <div class="r-plat-desc">
    <div
      :id="bodyId"
      ref="clipEl"
      data-nav-clip
      class="r-plat-desc__clip"
      :class="{ 'r-plat-desc__clip--faded': clipped }"
      :style="{ maxHeight: expanded ? undefined : `${COLLAPSED_HEIGHT_PX}px` }"
      @focusin="revealFocused"
    >
      <div ref="contentEl" class="r-plat-desc__content">
        <MdPreview
          :model-value="content"
          :theme="mdTheme"
          language="en-US"
          preview-theme="vuepress"
          code-theme="github"
        />
      </div>
    </div>
    <RButton
      v-if="overflows"
      variant="text"
      size="small"
      class="r-plat-desc__toggle"
      :append-icon="expanded ? 'mdi-chevron-up' : 'mdi-chevron-down'"
      :aria-expanded="expanded"
      :aria-controls="bodyId"
      @click="expanded = !expanded"
    >
      {{ expanded ? t("common.show-less") : t("common.show-more") }}
    </RButton>
  </div>
</template>

<style scoped>
/* `clip`, unlike `hidden`, can't be scrolled by focus or find-in-page. */
.r-plat-desc__clip {
  overflow: clip;
}
.r-plat-desc__clip--faded {
  mask-image: linear-gradient(to bottom, black 60%, transparent);
}

/* `flow-root` keeps the Markdown's margins inside the measured height, and
   `normal` stops InfoPanel's kept line breaks from spacing out the HTML. */
.r-plat-desc__content {
  display: flow-root;
  white-space: normal;
}

.r-plat-desc__toggle {
  margin-top: var(--r-space-1);
}

/* md-editor ships its own card and article-sized type; blend it into the header. */
.r-plat-desc :deep(.md-editor) {
  --md-bk-color: transparent;
  --md-color: var(--r-color-fg-secondary);
  background: transparent;
}
.r-plat-desc :deep(.md-editor-preview-wrapper) {
  padding: 0;
}
.r-plat-desc :deep(.md-editor-preview) {
  color: var(--r-color-fg-secondary);
  font-family: inherit;
  font-size: var(--r-font-size-sm);
  line-height: 1.5;
  text-align: start;
  word-break: normal;
  overflow-wrap: anywhere;
}
.r-plat-desc :deep(:is(h1, h2, h3, h4, h5, h6)) {
  margin: var(--r-space-3) 0 var(--r-space-1);
  padding: 0;
  border: 0;
  font-size: var(--r-font-size-md);
  color: var(--r-color-fg);
}
.r-plat-desc :deep(:is(p, ul, ol, table, pre, blockquote)) {
  margin: var(--r-space-2) 0;
}
.r-plat-desc :deep(ul:not(.contains-task-list)) {
  list-style: disc;
}
.r-plat-desc :deep(ol) {
  list-style: decimal;
}
.r-plat-desc :deep(li) {
  margin: 0;
}
.r-plat-desc :deep(em) {
  padding: 0;
  color: inherit;
}
.r-plat-desc :deep(a) {
  color: var(--r-color-brand-primary);
}
.r-plat-desc :deep(.md-editor-preview > :first-child) {
  margin-top: 0;
}
.r-plat-desc :deep(.md-editor-preview > :last-child) {
  margin-bottom: 0;
}
</style>
