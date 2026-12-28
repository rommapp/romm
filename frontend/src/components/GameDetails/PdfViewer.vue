<script setup lang="ts">
// PdfViewer (v2): PDF.js inside v2 chrome. A single bg-elevated panel hosts the
// toolbar and the pages, with no divider, so the pane reads as one surface.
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
import { useI18n } from "vue-i18n";
import PdfPageStrip from "@/components/GameDetails/PdfPageStrip.vue";
import PdfPasswordDialog from "@/components/GameDetails/PdfPasswordDialog.vue";
import { useIsAlive } from "@/composables/useIsAlive";
import { useReadingProgress } from "@/composables/useReadingProgress";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  REmptyState,
  RIcon,
  RProgressLinear,
  RSpinner,
  RTooltip,
} from "@/lib";
import "@/styles/pdfjs.css";
import { focusFromInput } from "@/utils/autofocus";
import {
  AnnotationMode,
  EventBus,
  FindState,
  IMAGES_URL,
  LinkTarget,
  openPdf,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
  type OpenPdf,
  type PDFDocumentProxy,
  type PDFPageView,
} from "@/utils/pdfjs";
import { printPdf } from "@/utils/printPdf";
import { ARROW_DIRECTIONS } from "@/utils/spatialNav";

const props = defineProps<{
  pdfUrl: string;
  /** ROM id + file id persist the reading position; without them the progress
   *  bar still tracks the session's page. */
  romId?: number;
  fileId?: number | undefined;
  /** Show a danger-tinted delete button at the end of the toolbar. */
  deletable?: boolean;
  /** Show a re-download button (next to Download) when a scraped source
   *  URL exists for this manual. */
  redownloadable?: boolean;
  /** Drive the re-download button's loading/disabled state. */
  redownloading?: boolean;
}>();

const emit = defineEmits<{
  delete: [];
  redownload: [];
}>();

// PDF.js builds a view per page up front, and stops scrolling between pages
// past this many.
const MAX_PAGES = 10_000;

const { t } = useI18n();
const snackbar = useSnackbar();
const alive = useIsAlive();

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

const fileName = computed(() => {
  const path = props.pdfUrl.split("?")[0] ?? "";
  const last = path.slice(path.lastIndexOf("/") + 1);
  try {
    return decodeURIComponent(last) || "manual.pdf";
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
    imageResourcesPath: IMAGES_URL,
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
    void restorePage(pdfViewer);
  });
  bus.on("pagechanging", ({ pageNumber }: { pageNumber: number }) => {
    page.value = pageNumber;
    setPage(pageNumber, pdfViewer.pagesCount);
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

  opened = openPdf(props.pdfUrl, askPassword);
  try {
    const document = await opened.document;
    if (!alive.value) return;
    if (document.numPages > MAX_PAGES) {
      failure.value = t("rom.manual-too-long");
      return;
    }
    unlock.value = null;
    pdfViewer.setDocument(document);
    linkService.setDocument(document);
  } catch (error) {
    if (!alive.value) return;
    console.error("Failed to load PDF", error);
    failure.value = t("rom.manual-load-failed");
  } finally {
    loading.value = false;
    askingPassword.value = false;
  }
}

/** Fit the pages again, unless the reader has picked a zoom of their own. */
function fitPages() {
  if (!alive.value || !viewer || !laidOut.value) return;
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
  switch (ARROW_DIRECTIONS[event.key]) {
    case "up":
      return scrollPages(0, -ARROW_SCROLL_PX);
    case "down":
      return scrollPages(0, ARROW_SCROLL_PX);
    case "left":
      return scrollPages(-ARROW_SCROLL_PX, 0) || turnPage(-1);
    case "right":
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
  printedPages.value === null ? t("common.print") : t("common.cancel"),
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
    snackbar.error(t("rom.pdf-print-failed"));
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

// ---------- Reading progress ----------
// PDFs are paginated, so progress is page-based: the saved page is restored
// exactly rather than approximated from a scroll offset.
const romIdRef = computed(() => props.romId ?? 0);
const fileIdRef = computed(() =>
  props.romId != null && props.fileId != null ? props.fileId : null,
);
const { progress, restore, setPage, suppressWhileRestoring } =
  useReadingProgress(romIdRef, fileIdRef);

async function restorePage(pdfViewer: PDFViewer) {
  // The viewer is already interactive while the saved position is in flight,
  // so a page the user turned to in the meantime wins over the restore.
  const pageBeforeRestore = pdfViewer.currentPageNumber;
  const { lastPage } = await restore();
  // An earlier jump would land on the wrong page, which would then be saved.
  await until(() => laidOut.value && pagesSized.value).toBe(true);
  if (!alive.value) return;
  const userNavigated = pdfViewer.currentPageNumber !== pageBeforeRestore;
  fitPages();
  if (
    !userNavigated &&
    lastPage &&
    lastPage > 1 &&
    lastPage <= pdfViewer.pagesCount
  ) {
    suppressWhileRestoring();
    pdfViewer.currentPageNumber = lastPage;
    fitPages();
  } else {
    setPage(pdfViewer.currentPageNumber, pdfViewer.pagesCount);
  }
}
</script>

<template>
  <div ref="root" class="r-pdfv">
    <div class="r-pdfv__toolbar">
      <div class="r-pdfv__tools">
        <RTooltip :text="t('rom.pdf-toggle-sidebar')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('rom.pdf-toggle-sidebar')"
              :aria-expanded="sidebarOpen"
              class="r-pdfv__btn"
              @click="sidebarOpen = !sidebarOpen"
            >
              <RIcon icon="mdi-menu" size="18" />
            </button>
          </template>
        </RTooltip>

        <span class="r-pdfv__sep" aria-hidden="true" />

        <RTooltip :text="t('common.first-page')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.first-page')"
              class="r-pdfv__btn"
              @click="goTo(1)"
            >
              <RIcon icon="mdi-page-first" size="18" />
            </button>
          </template>
        </RTooltip>

        <RTooltip :text="t('common.previous-page')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.previous-page')"
              class="r-pdfv__btn r-pdfv__btn--step"
              @click="goTo(page - 1)"
            >
              <RIcon icon="mdi-chevron-left" size="18" />
            </button>
          </template>
        </RTooltip>

        <input
          type="number"
          :value="page"
          min="1"
          :max="pagesCount || 1"
          class="r-pdfv__page-input"
          :aria-label="t('common.page')"
          @change="onPageInput"
        />
        <span class="r-pdfv__page-total">/ {{ pagesCount }}</span>

        <RTooltip :text="t('common.next-page')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.next-page')"
              class="r-pdfv__btn r-pdfv__btn--step"
              @click="goTo(page + 1)"
            >
              <RIcon icon="mdi-chevron-right" size="18" />
            </button>
          </template>
        </RTooltip>

        <RTooltip :text="t('common.last-page')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.last-page')"
              class="r-pdfv__btn"
              @click="goTo(pagesCount)"
            >
              <RIcon icon="mdi-page-last" size="18" />
            </button>
          </template>
        </RTooltip>
      </div>

      <div class="r-pdfv__tools r-pdfv__tools--document">
        <span class="r-pdfv__spacer r-pdfv__spacer--center" />

        <RTooltip :text="t('common.zoom-out')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.zoom-out')"
              class="r-pdfv__btn"
              @click="zoom(-1)"
            >
              <RIcon icon="mdi-magnify-minus-outline" size="18" />
            </button>
          </template>
        </RTooltip>

        <RTooltip :text="t('common.zoom-in')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.zoom-in')"
              class="r-pdfv__btn"
              @click="zoom(1)"
            >
              <RIcon icon="mdi-magnify-plus-outline" size="18" />
            </button>
          </template>
        </RTooltip>

        <RTooltip :text="t('common.search')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.search')"
              :aria-expanded="findOpen"
              class="r-pdfv__btn"
              @click="toggleFind"
            >
              <RIcon icon="mdi-text-search" size="18" />
            </button>
          </template>
        </RTooltip>

        <span class="r-pdfv__spacer" />

        <RTooltip :text="t('common.download')">
          <template #activator="{ props: activator }">
            <a
              v-bind="activator"
              :href="pdfUrl"
              :download="fileName"
              :aria-label="t('common.download')"
              class="r-pdfv__btn"
            >
              <RIcon icon="mdi-download" size="18" />
            </a>
          </template>
        </RTooltip>

        <RTooltip :text="printLabel">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="printLabel"
              class="r-pdfv__btn"
              @click="togglePrint"
            >
              <RIcon
                :icon="
                  printedPages === null ? 'mdi-printer-outline' : 'mdi-close'
                "
                size="18"
              />
            </button>
          </template>
        </RTooltip>
        <span
          v-if="printedPages !== null"
          class="r-pdfv__page-total"
          role="status"
        >
          {{ printedPages }} / {{ pagesCount }}
        </span>

        <RTooltip v-if="redownloadable" :text="t('rom.redownload')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('rom.redownload')"
              class="r-pdfv__btn"
              :class="{ 'r-pdfv__btn--loading': redownloading }"
              :disabled="redownloading"
              @click="emit('redownload')"
            >
              <RIcon icon="mdi-cloud-download-outline" size="18" />
            </button>
          </template>
        </RTooltip>

        <RTooltip v-if="deletable" :text="t('common.delete')">
          <template #activator="{ props: activator }">
            <button
              v-bind="activator"
              type="button"
              :aria-label="t('common.delete')"
              class="r-pdfv__btn r-pdfv__btn--danger"
              @click="emit('delete')"
            >
              <RIcon icon="mdi-delete-outline" size="18" />
            </button>
          </template>
        </RTooltip>
      </div>
    </div>

    <RProgressLinear
      :model-value="progress * 100"
      :height="2"
      :aria-label="t('rom.reading-progress')"
      class="r-pdfv__progress"
    />

    <div v-if="findOpen" role="search" class="r-pdfv__find">
      <input
        ref="findInput"
        v-model="query"
        type="text"
        class="r-pdfv__find-input"
        :aria-label="t('common.search')"
        :placeholder="t('common.search')"
        @keydown.enter.prevent="find(true, $event.shiftKey)"
      />
      <RTooltip :text="t('rom.pdf-match-case')">
        <template #activator="{ props: activator }">
          <button
            v-bind="activator"
            type="button"
            class="r-pdfv__btn"
            :class="{ 'r-pdfv__btn--on': matchCase }"
            :aria-label="t('rom.pdf-match-case')"
            :aria-pressed="matchCase"
            @click="matchCase = !matchCase"
          >
            <RIcon icon="mdi-format-letter-case" size="18" />
          </button>
        </template>
      </RTooltip>
      <RTooltip :text="t('rom.pdf-whole-words')">
        <template #activator="{ props: activator }">
          <button
            v-bind="activator"
            type="button"
            class="r-pdfv__btn"
            :class="{ 'r-pdfv__btn--on': wholeWords }"
            :aria-label="t('rom.pdf-whole-words')"
            :aria-pressed="wholeWords"
            @click="wholeWords = !wholeWords"
          >
            <RIcon icon="mdi-format-letter-matches" size="18" />
          </button>
        </template>
      </RTooltip>
      <span class="r-pdfv__find-count" role="status">
        <template v-if="query && notFound">{{
          t("common.no-results")
        }}</template>
        <template v-else-if="query"
          >{{ matches.current }} / {{ matches.total }}</template
        >
      </span>
      <button
        type="button"
        class="r-pdfv__btn"
        :aria-label="t('common.previous')"
        @click="find(true, true)"
      >
        <RIcon icon="mdi-chevron-up" size="18" />
      </button>
      <button
        type="button"
        class="r-pdfv__btn"
        :aria-label="t('common.next')"
        @click="find(true)"
      >
        <RIcon icon="mdi-chevron-down" size="18" />
      </button>
      <button
        type="button"
        class="r-pdfv__btn"
        :aria-label="t('common.close')"
        @click="closeFind"
      >
        <RIcon icon="mdi-close" size="18" />
      </button>
    </div>

    <div class="r-pdfv__body">
      <nav
        v-if="sidebarOpen && pdfDocument"
        class="r-pdfv__sidebar"
        :aria-label="t('common.page')"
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
          <REmptyState
            icon="mdi-lock-outline"
            :title="t('rom.pdf-password-needed')"
          >
            <template #actions>
              <RButton @click="askingPassword = true">
                {{ t("rom.unlock") }}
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
  /* Fills the parent container exactly: height comes from the chain
     `.r-det__panel → .r-media → .r-media__panel →
     .r-manual__viewer`, all flex-sized. The viewer never overflows
     so the only visible scroll is the PDF's own internal one. */
  height: 100%;
}

/* Toolbar inherits the parent's bg-elevated, so no separate background
   or divider so the surface reads as one continuous panel. */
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

.r-pdfv__btn {
  appearance: none;
  background: transparent;
  border: 0;
  cursor: pointer;
  padding: 6px;
  border-radius: var(--r-radius-md);
  color: var(--r-color-fg-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: inherit;
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-pdfv__btn:hover {
  background: var(--r-color-surface-hover);
  color: var(--r-color-fg);
}

/* A search option that is on. */
.r-pdfv__btn--on,
.r-pdfv__btn--on:hover {
  background: color-mix(in srgb, var(--r-color-brand-primary) 24%, transparent);
  color: var(--r-color-fg);
}

/* The narrowest toolbar has no room for previous and next, only first and last. */
html[data-bp~="xs"] .r-pdfv__btn--step {
  display: none;
}
/* Danger variant: Delete sits at the end of the toolbar, so it takes
   a danger-tinted foreground + hover so the destructive action reads
   different from the navigation/zoom siblings. */
.r-pdfv__btn--danger {
  color: var(--r-color-danger);
}
.r-pdfv__btn--danger:hover {
  background: color-mix(in srgb, var(--r-color-danger) 14%, transparent);
  color: var(--r-color-danger);
}
.r-pdfv__btn--loading {
  opacity: 0.6;
  cursor: not-allowed;
}
.r-pdfv__btn--loading:hover {
  background: transparent;
  color: var(--r-color-fg-secondary);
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
