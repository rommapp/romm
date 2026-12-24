import { useEventListener, useResizeObserver } from "@vueuse/core";
import { type Ref, computed, onMounted, ref, shallowRef } from "vue";

export interface ScrollTrackingOptions {
  containerEl: Readonly<Ref<HTMLElement | null>>;
  listEl: Readonly<Ref<HTMLElement | null>>;
  pageScroll: () => boolean;
}

export function useScrollTracking({
  containerEl,
  listEl,
  pageScroll,
}: ScrollTrackingOptions) {
  const scrollStart = ref(0);
  const containerSizePx = ref(0);

  // `listStartPx`: distance from the scroller's content start (the document's,
  // in page-scroll mode) to the virtualised inner's start edge. Captures any space taken by the
  // `#prepend` and `#sticky` slots above the inner. Tracked via a
  // ResizeObserver and a one-shot read on each scroll so the jump strip /
  // `scrollToIndex` math stays correct as the prepend's height changes
  // (e.g. the platform InfoPanel reflowing on viewport resize).
  const listStartPx = ref(0);

  // Scroll handling: passive listener; reads scrollStart and lets Vue's
  // reactivity batch downstream computeds into the next microtask.
  function onScroll(e: Event) {
    if (pageScroll()) return;
    scrollStart.value = (e.target as HTMLElement).scrollTop;
  }

  function readScroll() {
    if (pageScroll()) {
      scrollStart.value = window.scrollY;
      containerSizePx.value = window.innerHeight;
      return;
    }
    const container = containerEl.value;
    if (!container) return;
    scrollStart.value = container.scrollTop;
    containerSizePx.value = container.clientHeight;
  }

  // Container size + inner offset tracking.
  function syncListStart() {
    const list = listEl.value;
    if (!list) return;
    listStartPx.value = pageScroll()
      ? list.getBoundingClientRect().top + window.scrollY
      : list.offsetTop;
  }

  useResizeObserver(containerEl, () => {
    readScroll();
    syncListStart();
  });

  // Page-scroll mode: content above the list (outside its bands) can move it too.
  useEventListener(
    window,
    "scroll",
    () => {
      if (pageScroll()) scrollStart.value = window.scrollY;
    },
    { passive: true },
  );
  useEventListener(window, "resize", () => {
    if (!pageScroll()) return;
    readScroll();
    syncListStart();
  });
  useResizeObserver(
    computed(() => (pageScroll() ? document.body : null)),
    syncListStart,
  );

  // The siblings above the inner and the body: their height shifts `listStartPx`.
  const bandEls = shallowRef<HTMLElement[]>([]);
  useResizeObserver(bandEls, syncListStart);

  onMounted(() => {
    if (!containerEl.value) return;
    readScroll();
    syncListStart();

    const bands: HTMLElement[] = [];
    const list = listEl.value;
    for (const start of [list, list?.parentElement]) {
      let prev = start?.previousElementSibling;
      while (prev) {
        if (prev instanceof HTMLElement) bands.push(prev);
        prev = prev.previousElementSibling;
      }
    }
    bandEls.value = bands;
  });

  return { scrollStart, containerSizePx, listStartPx, onScroll };
}
