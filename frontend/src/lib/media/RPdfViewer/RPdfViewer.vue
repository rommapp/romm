<script setup lang="ts">
// RPdfViewer: shows a PDF with PDF.js, under its own toolbar. Actions of the
// caller's own go at the end of the toolbar, in the `actions` slot.
import { until, useEventListener, useResizeObserver } from "@vueuse/core";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  ref,
  shallowRef,
  useTemplateRef,
  watch,
} from "vue";
import { useChromeLabels } from "@/lib/a11y/chromeLabels";
import { RButton } from "@/lib/primitives/RButton";
import { REmptyState } from "@/lib/primitives/REmptyState";
import { RProgressLinear } from "@/lib/primitives/RProgressLinear";
import { RSpinner } from "@/lib/primitives/RSpinner";
import { focusFromInput } from "@/utils/autofocus";
import PdfPageStrip from "./PdfPageStrip.vue";
import PdfPasswordDialog from "./PdfPasswordDialog.vue";
import {
  AnnotationMode,
  EventBus,
  FindState,
  imagesUrl,
  LinkTarget,
  openPdf,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
  type OpenPdf,
  type PDFDocumentProxy,
  type PDFPageView,
} from "./pdfjs";
import "./pdfjs.css";
import { printPdf } from "./printPdf";

const props = defineProps<{
  src: string;
  /** Folder that serves PDF.js's cmaps, iccs, images, standard_fonts and wasm. */
  assetsUrl: string;
  /** Called once the document opens, for the page to start at. If the reader
   *  turns a page before it answers, they stay where they are. */
  findStartPage?: () => Promise<number | null>;
}>();

const emit = defineEmits<{
  /** The reader is on this page. Not sent for the jump to the start page. */
  pageChange: [page: number, pagesCount: number];
  printFailed: [];
}>();

defineSlots<{
  /** Buttons at the end of the toolbar. */
  actions?: () => unknown;
}>();

// PDF.js builds a view per page up front, and stops scrolling between pages
// past this many.
const MAX_PAGES = 10_000;

const labels = useChromeLabels();

const rootEl = useTemplateRef<HTMLDivElement>("root");
const containerEl = useTemplateRef<HTMLDivElement>("container");
const pagesEl = useTemplateRef<HTMLDivElement>("pages");
const pdfDocument = shallowRef<PDFDocumentProxy | null>(null);
const loading = ref(true);
const failure = ref<string | null>(null);
const page = ref(1);
const pagesCount = computed(() => pdfDocument.value?.numPages ?? 0);
/** Whether the pages are on screen, rather than in a hidden subtab. */
const laidOut = ref(false);
/** Whether every page has its own size, rather than the first page's. */
const pagesSized = ref(false);

const progress = computed(() =>
  pagesCount.value ? page.value / pagesCount.value : 0,
);

const fileName = computed(() => {
  const path = props.src.split("?")[0] ?? "";
  const last = path.slice(path.lastIndexOf("/") + 1);
  try {
    return decodeURIComponent(last) || "document.pdf";
  } catch {
    return last;
  }
});

// ---------- PDF.js ----------
let opened: OpenPdf | null = null;
let viewer: PDFViewer | null = null;
let eventBus: EventBus | null = null;

async function load(container: HTMLDivElement, pages: HTMLDivElement) {
  const bus = new EventBus();
  const linkService = new PDFLinkService({
    eventBus: bus,
    externalLinkTarget: LinkTarget.BLANK,
    externalLinkRel: "noopener noreferrer",
  });
  const pdfViewer = new PDFViewer({
    container,
    viewer: pages,
    eventBus: bus,
    linkService,
    findController: new PDFFindController({ eventBus: bus, linkService }),
    // Forms are drawn as part of the page rather than as fields to fill in.
    annotationMode: AnnotationMode.ENABLE,
    imageResourcesPath: imagesUrl(props.assetsUrl),
  });
  linkService.setViewer(pdfViewer);
  eventBus = bus;
  viewer = pdfViewer;

  // PDF.js ignores page changes before this event, so the controls wait for it.
  bus.on("pagesinit", () => {
    pdfDocument.value = pdfViewer.pdfDocument ?? null;
    // When this marker is selected, PDF.js copies with the Clipboard API instead
    // of the browser, and that API is missing on plain HTTP.
    if (!window.isSecureContext) {
      container.querySelector("#hiddenCopyElement")?.remove();
    }
    pdfViewer.currentScaleValue = "auto";
    void goToStartPage(pdfViewer);
  });
  bus.on("pagechanging", ({ pageNumber }: { pageNumber: number }) => {
    page.value = pageNumber;
    if (!jumpingToStart) emit("pageChange", pageNumber, pdfViewer.pagesCount);
  });
  bus.on("pagesloaded", () => {
    pagesSized.value = true;
  });
  // Keep text layers unfocusable, so Tab and the arrows don't stop at each one.
  bus.on("textlayerrendered", ({ source }: { source: PDFPageView }) => {
    const text = source.textLayer?.div;
    // PDF.js focuses the text a followed link leads to.
    const focused = !!text && text === document.activeElement;
    text?.removeAttribute("tabindex");
    if (focused) focusFromInput(container, { preventScroll: true });
  });
  bus.on("updatefindmatchescount", onMatchesCount);
  bus.on("updatefindcontrolstate", onFindState);

  opened = openPdf(props.src, props.assetsUrl, askPassword);
  try {
    const document = await opened.document;
    // The template's elements go when the viewer does.
    if (!containerEl.value) return;
    if (document.numPages > MAX_PAGES) {
      failure.value = labels.documentTooLong;
      return;
    }
    unlock.value = null;
    pdfViewer.setDocument(document);
    linkService.setDocument(document);
  } catch (error) {
    if (!containerEl.value) return;
    console.error("Failed to load PDF", error);
    failure.value = labels.documentLoadFailed;
  } finally {
    loading.value = false;
    askingPassword.value = false;
  }
}

/** Fit the pages again, unless the reader has picked a zoom of their own. */
function fitPages() {
  if (!containerEl.value || !viewer || !laidOut.value) return;
  // Fitting scrolls to the last recorded position, so record the current one first.
  viewer.update();
  if (viewer.currentScaleValue === "auto") viewer.currentScaleValue = "auto";
  viewer.update();
}

// PDF.js sizes pages to its container, so a viewer inside a hidden subtab
// waits until it is laid out.
useResizeObserver(containerEl, ([entry]) => {
  if (!entry) return;
  laidOut.value = entry.contentRect.width > 0;
  if (!laidOut.value) return;
  if (!viewer) {
    if (containerEl.value && pagesEl.value) {
      void load(containerEl.value, pagesEl.value);
    }
    return;
  }
  if (!pdfDocument.value) return;
  // Fitting changes the scroll area, so it waits for this layout to finish.
  requestAnimationFrame(fitPages);
});

onBeforeUnmount(() => {
  printJob?.abort();
  viewer?.setDocument(null);
  opened?.close();
});

// ---------- Password ----------
// Set while the document waits for its password.
const unlock = shallowRef<((password: string) => void) | null>(null);
const askingPassword = ref(false);
const wrongPassword = ref(false);

function askPassword(tryPassword: (password: string) => void, wrong: boolean) {
  unlock.value = tryPassword;
  wrongPassword.value = wrong;
  askingPassword.value = true;
  loading.value = false;
}

function onPassword(password: string) {
  loading.value = true;
  unlock.value?.(password);
}

// ---------- Paging & zoom ----------
function goTo(pageNumber: number) {
  if (!viewer || !pdfDocument.value) return;
  viewer.currentPageNumber = Math.min(
    pagesCount.value,
    Math.max(1, pageNumber),
  );
}

function onPageInput(event: Event) {
  const input = event.target as HTMLInputElement;
  if (Number.isInteger(input.valueAsNumber)) goTo(input.valueAsNumber);
  input.value = String(page.value);
}

const ARROW_SCROLL_PX = 60;

/** Scroll the pages. Returns false if they are already at that end. */
function scrollPages(left: number, top: number): boolean {
  const container = containerEl.value;
  if (!container) return false;
  const { scrollLeft, scrollTop } = container;
  container.scrollBy({ left, top, behavior: "instant" });
  return (
    container.scrollLeft !== scrollLeft || container.scrollTop !== scrollTop
  );
}

function turnPage(pages: number): boolean {
  const target = page.value + pages;
  if (target < 1 || target > pagesCount.value) return false;
  goTo(target);
  return true;
}

// The gamepad's arrow keys are synthetic, so the browser doesn't scroll for them.
// When zoomed in, a page pans to its edge before it turns.
function movePages(event: KeyboardEvent): boolean {
  switch (event.key) {
    case "ArrowUp":
      return scrollPages(0, -ARROW_SCROLL_PX);
    case "ArrowDown":
      return scrollPages(0, ARROW_SCROLL_PX);
    case "ArrowLeft":
      return scrollPages(-ARROW_SCROLL_PX, 0) || turnPage(-1);
    case "ArrowRight":
      return scrollPages(ARROW_SCROLL_PX, 0) || turnPage(1);
    default:
      return false;
  }
}

useEventListener(containerEl, "keydown", (event: KeyboardEvent) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  // At either end of the document, the key is left free to move focus.
  if (pdfDocument.value && movePages(event)) event.preventDefault();
});

function zoom(steps: number, origin?: [number, number]) {
  if (pdfDocument.value) viewer?.updateScale({ steps, origin });
}

// A trackpad pinch arrives as many small wheel events, so they add up to a step.
const WHEEL_STEP_PX = 10;
let wheelPx = 0;

useEventListener(
  containerEl,
  "wheel",
  (event: WheelEvent) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    const inPixels = event.deltaMode === WheelEvent.DOM_DELTA_PIXEL;
    wheelPx += inPixels ? event.deltaY : event.deltaY * WHEEL_STEP_PX;
    const box = containerEl.value?.getBoundingClientRect();
    if (!box || Math.abs(wheelPx) < WHEEL_STEP_PX) return;
    zoom(wheelPx < 0 ? 1 : -1, [
      event.clientX - box.left,
      event.clientY - box.top,
    ]);
    wheelPx = 0;
  },
  { passive: false },
);

// Only with the focus in here, so the browser's own zoom works everywhere else.
useEventListener(rootEl, "keydown", (event: KeyboardEvent) => {
  if (!event.ctrlKey && !event.metaKey) return;
  if (event.altKey || !pdfDocument.value || !viewer) return;
  // The plus shares its key with the equals sign on many layouts.
  if (event.key === "+" || event.key === "=") zoom(1);
  else if (event.key === "-") zoom(-1);
  else if (event.key === "0") viewer.currentScaleValue = "auto";
  else return;
  event.preventDefault();
});

// ---------- Printing ----------
const printedPages = ref<number | null>(null);
const printLabel = computed(() =>
  printedPages.value === null ? labels.print : labels.cancel,
);
let printJob: AbortController | null = null;

/** Print the document, or stop while its pages are still being drawn. */
async function togglePrint() {
  if (printJob) {
    printJob.abort();
    return;
  }
  if (!pdfDocument.value) return;
  const job = new AbortController();
  printJob = job;
  printedPages.value = 0;
  try {
    await printPdf(
      pdfDocument.value,
      (drawn) => {
        printedPages.value = drawn;
      },
      job.signal,
    );
  } catch (error) {
    if (job.signal.aborted) return;
    console.error("Failed to print a PDF", error);
    emit("printFailed");
  } finally {
    printJob = null;
    printedPages.value = null;
  }
}

// ---------- Sidebar ----------
const sidebarOpen = ref(false);

// ---------- Search ----------
interface MatchesCount {
  current: number;
  total: number;
}

const findOpen = ref(false);
const query = ref("");
const matchCase = ref(false);
const wholeWords = ref(false);
const matches = ref<MatchesCount>({ current: 0, total: 0 });
const notFound = ref(false);
const findInput = useTemplateRef<HTMLInputElement>("findInput");

interface FoundMatches {
  matchesCount: MatchesCount;
}

function onMatchesCount({ matchesCount }: FoundMatches) {
  matches.value = matchesCount;
}

function onFindState(found: FoundMatches & { state: number }) {
  notFound.value = found.state === FindState.NOT_FOUND;
  onMatchesCount(found);
}

function find(again: boolean, findPrevious = false) {
  eventBus?.dispatch("find", {
    source: null,
    type: again ? "again" : "",
    query: query.value,
    caseSensitive: matchCase.value,
    entireWord: wholeWords.value,
    highlightAll: true,
    findPrevious,
    matchDiacritics: false,
  });
}

watch([query, matchCase, wholeWords], () => find(false));

async function openFind() {
  findOpen.value = true;
  await nextTick();
  findInput.value?.select();
  focusFromInput(findInput.value);
}

function closeFind() {
  findOpen.value = false;
  eventBus?.dispatch("findbarclose", { source: null });
  focusFromInput(containerEl.value);
}

// The search bar is part of the viewer, not an overlay: Escape closes it from
// anywhere in here, and the arrows stay free to reach every control.
useEventListener(rootEl, "keydown", (event: KeyboardEvent) => {
  if (event.key !== "Escape" || !findOpen.value) return;
  event.preventDefault();
  closeFind();
});

function toggleFind() {
  if (findOpen.value) closeFind();
  else void openFind();
}

useEventListener(window, "keydown", (event: KeyboardEvent) => {
  if (!event.ctrlKey && !event.metaKey) return;
  if (event.altKey || event.shiftKey) return;
  // A viewer in a hidden subtab leaves the browser's own search and print alone.
  if (!pdfDocument.value || !containerEl.value?.clientWidth) return;
  const key = event.key.toLowerCase();
  if (key === "f") void openFind();
  else if (key === "p" && !printJob) void togglePrint();
  else if (key !== "p") return;
  event.preventDefault();
});

// ---------- Start page ----------
let jumpingToStart = false;

async function goToStartPage(pdfViewer: PDFViewer) {
  const pageBefore = pdfViewer.currentPageNumber;
  const startPage = (await props.findStartPage?.()) ?? null;
  // An earlier jump would land on the wrong page.
  await until(() => laidOut.value && pagesSized.value).toBe(true);
  if (!containerEl.value) return;
  const readerMoved = pdfViewer.currentPageNumber !== pageBefore;
  fitPages();
  if (
    !readerMoved &&
    startPage &&
    startPage > 1 &&
    startPage <= pdfViewer.pagesCount
  ) {
    jumpingToStart = true;
    pdfViewer.currentPageNumber = startPage;
    fitPages();
    requestAnimationFrame(() => {
      jumpingToStart = false;
    });
  } else {
    emit("pageChange", pdfViewer.currentPageNumber, pdfViewer.pagesCount);
  }
}
</script>

<template>
  <div ref="root" class="r-pdfv">
    <div class="r-pdfv__toolbar">
      <div class="r-pdfv__tools">
        <RButton
          variant="text"
          size="small"
          icon="mdi-menu"
          :tooltip="labels.toggleSidebar"
          :aria-label="labels.toggleSidebar"
          :aria-expanded="sidebarOpen"
          @click="sidebarOpen = !sidebarOpen"
        />

        <span class="r-pdfv__sep" aria-hidden="true" />

        <RButton
          variant="text"
          size="small"
          icon="mdi-page-first"
          :tooltip="labels.firstPage"
          :aria-label="labels.firstPage"
          @click="goTo(1)"
        />

        <RButton
          variant="text"
          size="small"
          icon="mdi-chevron-left"
          :tooltip="labels.previousPage"
          :aria-label="labels.previousPage"
          class="r-pdfv__step"
          @click="goTo(page - 1)"
        />

        <input
          type="number"
          :value="page"
          min="1"
          :max="pagesCount || 1"
          class="r-pdfv__page-input"
          :aria-label="labels.page"
          @change="onPageInput"
        />
        <span class="r-pdfv__page-total">/ {{ pagesCount }}</span>

        <RButton
          variant="text"
          size="small"
          icon="mdi-chevron-right"
          :tooltip="labels.nextPage"
          :aria-label="labels.nextPage"
          class="r-pdfv__step"
          @click="goTo(page + 1)"
        />

        <RButton
          variant="text"
          size="small"
          icon="mdi-page-last"
          :tooltip="labels.lastPage"
          :aria-label="labels.lastPage"
          @click="goTo(pagesCount)"
        />
      </div>

      <div class="r-pdfv__tools r-pdfv__tools--document">
        <span class="r-pdfv__spacer r-pdfv__spacer--center" />

        <RButton
          variant="text"
          size="small"
          icon="mdi-magnify-minus-outline"
          :tooltip="labels.zoomOut"
          :aria-label="labels.zoomOut"
          @click="zoom(-1)"
        />

        <RButton
          variant="text"
          size="small"
          icon="mdi-magnify-plus-outline"
          :tooltip="labels.zoomIn"
          :aria-label="labels.zoomIn"
          @click="zoom(1)"
        />

        <RButton
          variant="text"
          size="small"
          icon="mdi-text-search"
          :tooltip="labels.search"
          :aria-label="labels.search"
          :aria-expanded="findOpen"
          @click="toggleFind"
        />

        <span class="r-pdfv__spacer" />

        <RButton
          :href="src"
          :download="fileName"
          variant="text"
          size="small"
          icon="mdi-download"
          :tooltip="labels.download"
          :aria-label="labels.download"
        />

        <RButton
          variant="text"
          size="small"
          :icon="printedPages === null ? 'mdi-printer-outline' : 'mdi-close'"
          :tooltip="printLabel"
          :aria-label="printLabel"
          @click="togglePrint"
        />
        <span
          v-if="printedPages !== null"
          class="r-pdfv__page-total"
          role="status"
        >
          {{ printedPages }} / {{ pagesCount }}
        </span>

        <slot name="actions" />
      </div>
    </div>

    <RProgressLinear
      :model-value="progress * 100"
      :height="2"
      :aria-label="labels.readingProgress"
      class="r-pdfv__progress"
    />

    <div v-if="findOpen" role="search" class="r-pdfv__find">
      <input
        ref="findInput"
        v-model="query"
        type="text"
        class="r-pdfv__find-input"
        :aria-label="labels.search"
        :placeholder="labels.search"
        @keydown.enter.prevent="find(true, $event.shiftKey)"
      />
      <RButton
        variant="text"
        size="small"
        icon="mdi-format-letter-case"
        :tooltip="labels.matchCase"
        :aria-label="labels.matchCase"
        :active="matchCase"
        @click="matchCase = !matchCase"
      />
      <RButton
        variant="text"
        size="small"
        icon="mdi-format-letter-matches"
        :tooltip="labels.wholeWords"
        :aria-label="labels.wholeWords"
        :active="wholeWords"
        @click="wholeWords = !wholeWords"
      />
      <span class="r-pdfv__find-count" role="status">
        <template v-if="query && notFound">{{ labels.noResults }}</template>
        <template v-else-if="query"
          >{{ matches.current }} / {{ matches.total }}</template
        >
      </span>
      <RButton
        variant="text"
        size="small"
        icon="mdi-chevron-up"
        :aria-label="labels.previous"
        @click="find(true, true)"
      />
      <RButton
        variant="text"
        size="small"
        icon="mdi-chevron-down"
        :aria-label="labels.next"
        @click="find(true)"
      />
      <RButton
        variant="text"
        size="small"
        icon="mdi-close"
        :aria-label="labels.close"
        @click="closeFind"
      />
    </div>

    <div class="r-pdfv__body">
      <nav
        v-if="sidebarOpen && pdfDocument"
        class="r-pdfv__sidebar"
        :aria-label="labels.page"
      >
        <PdfPageStrip :document="pdfDocument" :page="page" @select="goTo" />
      </nav>
      <div class="r-pdfv__viewer">
        <!-- PDF.js needs an absolutely positioned scroll container. -->
        <div ref="container" class="r-pdfv__pages" tabindex="0">
          <div ref="pages" class="pdfViewer" />
        </div>
        <div v-if="loading" class="r-pdfv__overlay">
          <RSpinner :size="28" />
        </div>
        <div v-else-if="failure" class="r-pdfv__overlay">
          <REmptyState icon="mdi-file-alert-outline" :title="failure" />
        </div>
        <div v-else-if="unlock" class="r-pdfv__overlay">
          <REmptyState icon="mdi-lock-outline" :title="labels.passwordNeeded">
            <template #actions>
              <RButton @click="askingPassword = true">
                {{ labels.unlock }}
              </RButton>
            </template>
          </REmptyState>
        </div>
      </div>
    </div>

    <PdfPasswordDialog
      v-model="askingPassword"
      :wrong="wrongPassword"
      :busy="loading"
      @submit="onPassword"
    />
  </div>
</template>

<style scoped>
.r-pdfv {
  display: flex;
  flex-direction: column;
  /* Fills the parent, which sets the height. The viewer never overflows, so
     the only visible scroll is the PDF's own. */
  height: 100%;
}

/* No background or divider, so the toolbar and the parent read as one panel. */
.r-pdfv__toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 6px 10px;
}
/* When one row is too narrow, the document tools wrap to the next row together. */
.r-pdfv__tools {
  display: flex;
  align-items: center;
  gap: 2px;
}
.r-pdfv__tools--document {
  flex: 1;
}
.r-pdfv__sep {
  width: 1px;
  height: 18px;
  background: var(--r-color-border);
  margin: 0 6px;
}
.r-pdfv__spacer {
  flex: 1;
}
html[data-bp~="xs"] .r-pdfv__spacer--center {
  display: none;
}

/* The narrowest toolbar has no room for previous and next, only first and last. */
html[data-bp~="xs"] .r-pdfv__step {
  display: none;
}

.r-pdfv__page-input {
  width: 48px;
  text-align: center;
  background: transparent;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
  color: var(--r-color-fg);
  font-family: inherit;
  font-size: 12px;
  padding: 2px 4px;
  margin-left: 6px;
  -moz-appearance: textfield;
  appearance: textfield;
  transition: border-color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-pdfv__page-input::-webkit-outer-spin-button,
.r-pdfv__page-input::-webkit-inner-spin-button {
  -webkit-appearance: none;
  margin: 0;
}
.r-pdfv__page-input:focus {
  outline: none;
  border-color: var(--r-color-brand-primary);
}
.r-pdfv__page-total {
  font-size: 12px;
  color: var(--r-color-fg-muted);
  margin: 0 6px 0 4px;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.r-pdfv__progress {
  flex-shrink: 0;
}

.r-pdfv__find {
  display: flex;
  align-items: center;
  gap: var(--r-space-1);
  padding: 6px 10px;
}
.r-pdfv__find-input {
  flex: 1;
  min-width: 0;
  max-width: 280px;
  background: transparent;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-sm);
  color: var(--r-color-fg);
  font-family: inherit;
  font-size: var(--r-font-size-sm);
  padding: var(--r-space-1) var(--r-space-2);
}
/* The search buttons leave no room for the text beside them on a phone. */
html[data-bp~="xs"] .r-pdfv__find {
  flex-wrap: wrap;
}
html[data-bp~="xs"] .r-pdfv__find-input {
  flex-basis: 100%;
  max-width: none;
}
.r-pdfv__find-input:focus {
  outline: none;
  border-color: var(--r-color-brand-primary);
}
.r-pdfv__find-count {
  min-width: 56px;
  text-align: center;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-muted);
  font-variant-numeric: tabular-nums;
}

/* min-height: 0 lets the body shrink below its content, so the only visible
   scroll is the document's own. */
.r-pdfv__body {
  flex: 1;
  min-height: 0;
  display: flex;
}
.r-pdfv__sidebar {
  flex: 0 0 136px;
  padding: var(--r-space-2);
}
html[data-bp~="xs"] .r-pdfv__sidebar {
  flex-basis: 112px;
  padding: var(--r-space-1);
}
.r-pdfv__viewer {
  position: relative;
  flex: 1;
  min-width: 0;
}
.r-pdfv__pages {
  position: absolute;
  inset: 0;
  overflow: auto;
}
.r-pdfv__overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
}
</style>
