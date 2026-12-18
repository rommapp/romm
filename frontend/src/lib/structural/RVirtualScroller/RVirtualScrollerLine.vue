<script setup lang="ts">
// One mounted line of the scroller: its cells, side by side across the cross
// axis. Internal: only RVirtualScroller renders it.
import { computed } from "vue";
import type { RenderedLine } from "./types";

const props = defineProps<{
  line: RenderedLine;
  vertical: boolean;
  perLine: number;
  crossGap: number;
  /** Set on a section header: it sits in its box's flow and sticks this many
   *  pixels from the viewport's start edge, instead of being positioned. */
  pinAt?: number | undefined;
}>();

defineSlots<{
  default(props: { item: unknown; index: number }): unknown;
}>();

const pinned = computed(() => props.pinAt !== undefined);
// A header is one cell wide, however many a body line holds.
const grid = computed(() => !pinned.value && props.perLine > 1);

const style = computed<Record<string, string>>(() => {
  const { line, vertical, perLine, crossGap, pinAt } = props;
  if (pinAt !== undefined) {
    return vertical
      ? { height: `${line.size}px`, top: `${pinAt}px` }
      : { width: `${line.size}px`, height: "100%", left: `${pinAt}px` };
  }
  const out: Record<string, string> = {
    transform: vertical
      ? `translateY(${line.top}px)`
      : `translateX(${line.top}px)`,
  };
  // A horizontal line has no natural width, and the cells of a grid line
  // stretch to the line's size.
  if (!vertical) out.width = `${line.size}px`;
  else if (perLine > 1) out.height = `${line.size}px`;
  if (perLine > 1) {
    out.gap = `${crossGap}px`;
    // Every cell takes the same share, so a partial last line stays ragged
    // instead of stretching its cells.
    out["--r-virtual-scroller-cell"] =
      `calc((100% - ${(perLine - 1) * crossGap}px) / ${perLine})`;
  }
  return out;
});
</script>

<template>
  <div
    class="r-virtual-scroller__item"
    :class="{
      'r-virtual-scroller__item--pinned': pinned,
      'r-virtual-scroller__item--horizontal': !vertical && !pinned,
      'r-virtual-scroller__item--grid': grid,
    }"
    :style="style"
  >
    <template v-if="!grid">
      <template v-for="cell in line.cells" :key="cell.key">
        <slot :item="cell.item" :index="cell.index" />
      </template>
    </template>
    <template v-else>
      <div
        v-for="cell in line.cells"
        :key="cell.key"
        class="r-virtual-scroller__cell"
      >
        <slot :item="cell.item" :index="cell.index" />
      </div>
    </template>
  </div>
</template>

<style scoped>
.r-virtual-scroller__item {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
}

/* A horizontal line is a column: it takes its width from its style and the
   container's full height. */
.r-virtual-scroller__item--horizontal {
  right: auto;
  bottom: 0;
}

.r-virtual-scroller__item.r-virtual-scroller__item--pinned {
  position: sticky;
  z-index: 2;
  /* The inline style sets the one offset that applies. */
  top: auto;
  left: auto;
  right: auto;
  bottom: auto;
}

.r-virtual-scroller__item--grid {
  display: flex;
}

.r-virtual-scroller__item--horizontal.r-virtual-scroller__item--grid {
  flex-direction: column;
}

/* A fixed share of the cross axis, set per line; `min-*: 0` lets a cell shrink
   below its content. */
.r-virtual-scroller__cell {
  flex: 0 0 var(--r-virtual-scroller-cell);
  min-width: 0;
  min-height: 0;
}
</style>
