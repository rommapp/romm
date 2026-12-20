import {
  computed,
  type ComputedRef,
  onScopeDispose,
  type Ref,
  watchEffect,
} from "vue";

export interface ScrollPaddingOptions {
  pageMode: Ref<boolean>;
  start: () => number;
  end: () => number;
}

const SCROLL_PADDING_START_VAR = "--r-virtual-scroller-inset-start";
const SCROLL_PADDING_END_VAR = "--r-virtual-scroller-inset-end";

export function useScrollPadding(
  options: ScrollPaddingOptions,
): ComputedRef<Record<string, string>> {
  let restore: (() => void) | null = null;

  watchEffect(() => {
    restore?.();
    restore = null;
    if (!options.pageMode.value || typeof document === "undefined") return;
    const style = document.documentElement.style;
    const before = [style.scrollPaddingTop, style.scrollPaddingBottom];
    style.scrollPaddingTop = `${options.start()}px`;
    style.scrollPaddingBottom = `${options.end()}px`;
    restore = () => {
      style.scrollPaddingTop = before[0]!;
      style.scrollPaddingBottom = before[1]!;
    };
  });
  onScopeDispose(() => restore?.());

  return computed(() =>
    options.pageMode.value
      ? {}
      : {
          [SCROLL_PADDING_START_VAR]: `${options.start()}px`,
          [SCROLL_PADDING_END_VAR]: `${options.end()}px`,
        },
  );
}
