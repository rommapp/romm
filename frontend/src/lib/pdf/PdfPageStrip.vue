<script setup lang="ts">
// PdfPageStrip: a strip of thumbnails that mounts only
// the ones near its view.
import { computed, onMounted, useTemplateRef, watch } from "vue";
import { RVirtualScroller } from "@/lib/ui/structural/RVirtualScroller";
import PdfThumbnail from "./PdfThumbnail.vue";
import type { PDFDocumentProxy } from "./pdfjs";

const props = defineProps<{
  document: Pick<PDFDocumentProxy, "numPages" | "getPage">;
  page: number;
  /** The word for a page, which names each thumbnail with its number. */
  pageLabel: string;
}>();

const emit = defineEmits<{ select: [pageNumber: number] }>();

const THUMBNAIL_HEIGHT_PX = 168;

const pageNumbers = computed(() =>
  Array.from({ length: props.document.numPages }, (_, index) => index + 1),
);

const scroller = useTemplateRef("scroller");

/** Scroll the current page's thumbnail to the middle, unless it is already visible. */
function revealPage() {
  if (!scroller.value?.containerEl) return;
  const { containerEl, listStartPx, scrollStartPx, scrollTo } = scroller.value;
  const roomPx = containerEl.clientHeight - THUMBNAIL_HEIGHT_PX;
  const startPx = listStartPx + (props.page - 1) * THUMBNAIL_HEIGHT_PX;
  if (startPx < scrollStartPx || startPx > scrollStartPx + roomPx) {
    scrollTo(startPx - roomPx / 2);
  }
}

onMounted(revealPage);
watch(() => props.page, revealPage, { flush: "post" });
</script>

<template>
  <RVirtualScroller
    ref="scroller"
    class="r-scroll-hidden"
    :items="pageNumbers"
    :get-item-key="(pageNumber) => pageNumber"
    :get-item-thickness-px="() => THUMBNAIL_HEIGHT_PX"
    :overscan-tracks="4"
  >
    <template #default="{ item: pageNumber }">
      <PdfThumbnail
        :document="document"
        :page-number="pageNumber"
        :page-label="pageLabel"
        :active="pageNumber === page"
        :style="{ height: `${THUMBNAIL_HEIGHT_PX}px` }"
        @select="emit('select', $event)"
      />
    </template>
  </RVirtualScroller>
</template>
