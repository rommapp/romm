<script setup lang="ts">
// PdfThumbnail: one page of the PdfViewer sidebar, drawn once it is in view.
import { useIntersectionObserver } from "@vueuse/core";
import { onBeforeUnmount, useTemplateRef } from "vue";
import { useI18n } from "vue-i18n";
import { useIsAlive } from "@/composables/useIsAlive";
import type { PDFDocumentProxy } from "@/utils/pdfjs";

const props = defineProps<{
  document: Pick<PDFDocumentProxy, "getPage">;
  pageNumber: number;
  active: boolean;
}>();

const emit = defineEmits<{ select: [pageNumber: number] }>();

const THUMBNAIL_WIDTH_PX = 96;

const { t } = useI18n();
const root = useTemplateRef<HTMLButtonElement>("root");
const canvas = useTemplateRef<HTMLCanvasElement>("canvas");
const alive = useIsAlive();
let cancelDrawing: (() => void) | null = null;

async function draw() {
  try {
    const page = await props.document.getPage(props.pageNumber);
    if (!alive.value || !canvas.value || !root.value) return;
    const { width, height } = page.getViewport({ scale: 1 });
    // Without the height limit, a tall, narrow page would need a huge canvas.
    const fit = Math.min(
      THUMBNAIL_WIDTH_PX / width,
      root.value.clientHeight / height,
    );
    const viewport = page.getViewport({ scale: fit * window.devicePixelRatio });
    canvas.value.width = viewport.width;
    canvas.value.height = viewport.height;
    const task = page.render({ canvas: canvas.value, viewport });
    cancelDrawing = () => task.cancel();
    await task.promise;
  } catch (error) {
    if (alive.value) console.error("Failed to draw a PDF thumbnail", error);
  }
}

const { stop } = useIntersectionObserver(root, ([entry]) => {
  if (!entry?.isIntersecting) return;
  stop();
  void draw();
});

onBeforeUnmount(() => cancelDrawing?.());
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
    <canvas
      ref="canvas"
      class="r-pdft__canvas"
      :style="{ width: `${THUMBNAIL_WIDTH_PX}px` }"
    />
    <span class="r-pdft__number">{{ pageNumber }}</span>
  </button>
</template>

<style scoped>
.r-pdft {
  appearance: none;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--r-space-1);
  width: 100%;
  padding: var(--r-space-2);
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
.r-pdft__canvas {
  flex: 1;
  min-height: 0;
  object-fit: contain;
  background: var(--r-color-surface);
}
</style>
