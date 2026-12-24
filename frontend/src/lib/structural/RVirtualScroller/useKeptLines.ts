import { useEventListener } from "@vueuse/core";
import { computed, type ComputedRef, type Ref, ref } from "vue";
import { VIRTUAL_SCROLLER_LINE_ATTRIBUTE } from "./RVirtualScrollerLine";
import type { ItemKey } from "./types";
import type { LineGeometry } from "./useLineGeometry";

export interface KeptLinesOptions {
  containerEl: Ref<HTMLElement | null>;
  geometry: LineGeometry;
  items: () => readonly unknown[];
  getItemKey: () => ((item: unknown, index: number) => ItemKey) | undefined;
  keepMounted: () => number | null | undefined;
}

const CELL_CLASS = "r-virtual-scroller__cell";

function itemHolding(
  container: HTMLElement | null,
  geometry: LineGeometry,
  node: EventTarget | null,
): number | null {
  if (!container || !(node instanceof Element)) return null;
  const line = node.closest(`[${VIRTUAL_SCROLLER_LINE_ATTRIBUTE}]`);
  if (!line || !container.contains(line)) return null;
  const cell = node.closest(`.${CELL_CLASS}`);
  const offset =
    cell && cell.parentElement === line
      ? Array.prototype.indexOf.call(line.children, cell)
      : 0;
  return (
    geometry.lineFirstItem(
      Number(line.getAttribute(VIRTUAL_SCROLLER_LINE_ATTRIBUTE)),
    ) + offset
  );
}

export function useKeptLines(options: KeptLinesOptions): ComputedRef<number[]> {
  const focusedKey = ref<ItemKey | null>(null);
  const keyOf = (item: unknown, index: number): ItemKey =>
    options.getItemKey()?.(item, index) ?? index;

  const follow = (node: EventTarget | null) => {
    const index = itemHolding(
      options.containerEl.value,
      options.geometry,
      node,
    );
    const item = index === null ? undefined : options.items()[index];
    focusedKey.value =
      index === null || item === undefined ? null : keyOf(item, index);
  };

  useEventListener(options.containerEl, "focusin", (event: FocusEvent) =>
    follow(event.target),
  );
  useEventListener(options.containerEl, "focusout", (event: FocusEvent) => {
    if (event.relatedTarget) follow(event.relatedTarget);
  });

  const focusedIndex = computed(() => {
    const key = focusedKey.value;
    if (key === null) return -1;
    const items = options.items();
    if (!options.getItemKey()) return typeof key === "number" ? key : -1;
    return items.findIndex((item, index) => keyOf(item, index) === key);
  });

  return computed(() => {
    const kept: number[] = [];
    const count = options.items().length;
    if (focusedIndex.value >= 0 && focusedIndex.value < count) {
      kept.push(options.geometry.lineOfItem(focusedIndex.value));
    }
    const index = options.keepMounted();
    if (index != null && index >= 0 && index < count) {
      kept.push(options.geometry.lineOfItem(index));
    }
    return kept;
  });
}
