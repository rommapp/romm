<script setup lang="ts">
// PdfThumbnail: one page of the PdfViewer sidebar, drawn once it scrolls into view.
import { useIntersectionObserver } from "@vueuse/core";
import { onBeforeUnmount, shallowRef, useTemplateRef, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { PDFDocumentProxy } from "@/utils/pdfjs";

const props = defineProps<{
  document: PDFDocumentProxy;
  pageNumber: number;
  active: boolean;
}>();

const emit = defineEmits<{ select: [pageNumber: number] }>();

const THUMBNAIL_WIDTH = 96;

const { t } = useI18n();
const root = useTemplateRef<HTMLButtonElement>("root");
const canvas = useTemplateRef<HTMLCanvasElement>("canvas");
const cancelDrawing = shallowRef<(() => void) | null>(null);
let gone = false;

async function draw() {
  try {
    const page = await props.document.getPage(props.pageNumber);
    if (gone || !canvas.value) return;
    const { width } = page.getViewport({ scale: 1 });
    const scale = (THUMBNAIL_WIDTH / width) * window.devicePixelRatio;
    const viewport = page.getViewport({ scale });
    canvas.value.width = viewport.width;
    canvas.value.height = viewport.height;
    const task = page.render({ canvas: canvas.value, viewport });
    cancelDrawing.value = () => task.cancel();
    await task.promise;
  } catch (error) {
    if (!gone) console.error("Failed to draw a PDF thumbnail", error);
  }
}

const { stop } = useIntersectionObserver(root, ([entry]) => {
  if (!entry?.isIntersecting) return;
  stop();
  void draw();
});

watch(
  () => props.active,
  (active) => {
    if (active) root.value?.scrollIntoView({ block: "nearest" });
  },
  { flush: "post" },
);

onBeforeUnmount(() => {
  gone = true;
  cancelDrawing.value?.();
});
</script>

<template>
  <button
    ref="root"
    type="button"
    class="r-pdft"
    :class="{ 'r-pdft--active': active }"
    :aria-label="`${t('common.page')} ${pageNumber}`"
    :aria-current="active ? 'page' : undefined"
    @click="emit('select', pageNumber)"
  >
    <canvas ref="canvas" class="r-pdft__canvas" />
    <span class="r-pdft__number">{{ pageNumber }}</span>
  </button>
</template>

<style scoped>
.r-pdft {
  appearance: none;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  width: 100%;
  padding: 8px;
  background: transparent;
  border: 0;
  border-radius: var(--r-radius-md);
  color: var(--r-color-fg-muted);
  font-family: inherit;
  font-size: var(--r-font-size-xs);
  cursor: pointer;
}
.r-pdft:hover {
  background: var(--r-color-surface-hover);
}
.r-pdft--active {
  background: color-mix(in srgb, var(--r-color-brand-primary) 24%, transparent);
  color: var(--r-color-fg);
}
/* The ratio only holds the place of a page that has not been drawn yet. */
.r-pdft__canvas {
  width: 96px;
  aspect-ratio: auto 0.75;
  background: var(--r-color-surface);
}
</style>
