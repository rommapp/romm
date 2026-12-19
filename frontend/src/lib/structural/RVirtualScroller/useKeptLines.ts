import { useEventListener } from "@vueuse/core";
import { computed, type ComputedRef, type Ref, ref, watch } from "vue";
import { VIRTUAL_SCROLLER_LINE_ATTRIBUTE } from "./RVirtualScrollerLine";
import type { LineGeometry } from "./useLineGeometry";

export interface KeptLinesOptions {
  containerEl: Ref<HTMLElement | null>;
  geometry: LineGeometry;
  items: () => readonly unknown[];
  keepMounted: () => number | null | undefined;
}

function lineHolding(
  container: HTMLElement | null,
  node: EventTarget | null,
): number | null {
  if (!container || !(node instanceof Element)) return null;
  const line = node.closest(`[${VIRTUAL_SCROLLER_LINE_ATTRIBUTE}]`);
  if (!line || !container.contains(line)) return null;
  return Number(line.getAttribute(VIRTUAL_SCROLLER_LINE_ATTRIBUTE));
}

export function useKeptLines(options: KeptLinesOptions): ComputedRef<number[]> {
  const focusedLine = ref<number | null>(null);
  const follow = (node: EventTarget | null) => {
    focusedLine.value = lineHolding(options.containerEl.value, node);
  };

  useEventListener(options.containerEl, "focusin", (event: FocusEvent) =>
    follow(event.target),
  );
  useEventListener(options.containerEl, "focusout", (event: FocusEvent) => {
    if (event.relatedTarget) follow(event.relatedTarget);
  });
  watch(options.items, () => follow(document.activeElement), {
    flush: "post",
  });

  return computed(() => {
    const kept: number[] = [];
    if (focusedLine.value !== null) kept.push(focusedLine.value);
    const index = options.keepMounted();
    if (index != null && index >= 0 && index < options.items().length) {
      kept.push(options.geometry.lineOfItem(index));
    }
    return kept;
  });
}
