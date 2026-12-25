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
  const scrollStartPx = ref(0);
  const containerSizePx = ref(0);

  // Distance from the scroller's content start (the document's, in page-scroll
  // mode) to the list's start edge, past the `#prepend` and `#sticky` bands.
  const listStartPx = ref(0);

  // Scroll handling: passive listener; updates `scrollStartPx` and lets Vue's
  // reactivity batch downstream computeds into the next microtask.
  function onScroll(e: Event) {
    if (pageScroll()) return;
    scrollStartPx.value = (e.target as HTMLElement).scrollTop;
  }

  function readScroll() {
    if (pageScroll()) {
      scrollStartPx.value = window.scrollY;
      containerSizePx.value = window.innerHeight;
      return;
    }
    const container = containerEl.value;
    if (!container) return;
    scrollStartPx.value = container.scrollTop;
    containerSizePx.value = container.clientHeight;
  }

  // Container size and list start tracking.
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
      if (pageScroll()) scrollStartPx.value = window.scrollY;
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

  // The siblings above the list and the body: their height shifts `listStartPx`.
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

  return { scrollStartPx, containerSizePx, listStartPx, onScroll };
}
