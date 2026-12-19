import { useEventListener, useResizeObserver } from "@vueuse/core";
import {
  type ComputedRef,
  type Ref,
  nextTick,
  onMounted,
  ref,
  shallowRef,
  watch,
  computed,
} from "vue";

export interface ScrollTrackingOptions {
  containerEl: Ref<HTMLElement | null>;
  innerEl: Ref<HTMLElement | null>;
  vertical: ComputedRef<boolean>;
  /** The document scrolls instead of the container. */
  pageMode: ComputedRef<boolean>;
}

/** The scroller's reading of the world, on its main axis: how far it is
 *  scrolled, how big the viewport is, and where the list starts inside the
 *  scroll content. */
export function useScrollTracking({
  containerEl,
  innerEl,
  vertical,
  pageMode,
}: ScrollTrackingOptions) {
  // `scrollTop` and the height when vertical, `scrollLeft` and the width when
  // horizontal. In page mode they are the document's.
  const scrollTop = ref(0);
  const containerExtent = ref(0);
  // Distance from the scroll content's start to the virtualised inner's start
  // edge: the space taken by `#prepend` and `#sticky`. Tracked with a
  // ResizeObserver, so `scrollToIndex` stays right as the prepend reflows.
  const innerOffsetTop = ref(0);

  function onScroll(e: Event) {
    if (pageMode.value) return;
    const el = e.target as HTMLElement;
    scrollTop.value = vertical.value ? el.scrollTop : el.scrollLeft;
  }

  function readScroll() {
    if (pageMode.value) {
      scrollTop.value = window.scrollY;
      containerExtent.value = window.innerHeight;
      return;
    }
    const container = containerEl.value;
    if (!container) return;
    scrollTop.value = vertical.value
      ? container.scrollTop
      : container.scrollLeft;
    containerExtent.value = vertical.value
      ? container.clientHeight
      : container.clientWidth;
  }

  function syncInnerOffset() {
    const inner = innerEl.value;
    if (!inner) return;
    if (pageMode.value) {
      innerOffsetTop.value = inner.getBoundingClientRect().top + window.scrollY;
    } else {
      innerOffsetTop.value = vertical.value
        ? inner.offsetTop
        : inner.offsetLeft;
    }
  }

  const measure = () => {
    readScroll();
    syncInnerOffset();
  };

  useResizeObserver(containerEl, measure);

  // Page-scroll mode: content above the list (outside its bands) can move it too.
  useEventListener(
    window,
    "scroll",
    () => {
      if (pageMode.value) scrollTop.value = window.scrollY;
    },
    { passive: true },
  );
  useEventListener(window, "resize", () => {
    if (pageMode.value) measure();
  });
  useResizeObserver(
    computed(() => (pageMode.value ? document.body : null)),
    syncInnerOffset,
  );

  // The siblings above the inner and the body: their height shifts the offset.
  const bandEls = shallowRef<HTMLElement[]>([]);
  useResizeObserver(bandEls, syncInnerOffset);

  onMounted(() => {
    if (!containerEl.value) return;
    measure();
    const bands: HTMLElement[] = [];
    const inner = innerEl.value;
    for (const start of [inner, inner?.parentElement]) {
      let prev = start?.previousElementSibling;
      while (prev) {
        if (prev instanceof HTMLElement) bands.push(prev);
        prev = prev.previousElementSibling;
      }
    }
    bandEls.value = bands;
  });

  // The axis swap changes which scroll offset and size are read.
  watch(vertical, () => {
    void nextTick(measure);
  });

  return { scrollTop, containerExtent, innerOffsetTop, onScroll };
}
