<script setup lang="ts" generic="T">
// RTable: generic CSS-grid sortable table primitive.
//
// Visual + interaction language extracted from the gallery list view
// (`GameListHeader` / `GameListRow`) so every "table" surface in the
// app reads as a sibling: glass container, hairline-divided rows,
// sortable headers with a sliding direction icon, hover tint, skeleton
// rows during load, and an empty state when there's nothing to show.
//
// Generic `<T>` so consumers get full type-safety on the cell-slot
// payload (`{ row: T }`).
//
// Usage:
//   <RTable
//     :columns="cols"
//     :items="rows"
//     :item-key="(r) => r.id"
//     :sort-key="sortKey"
//     :sort-dir="sortDir"
//     @update:sort="onSort"
//   >
//     <template #cell.platform="{ row }">…</template>
//     <template #cell.actions="{ row }">…</template>
//   </RTable>
//
// Sort emits the new (key, dir): toggling direction on the active
// column or starting at "asc" on a new column. The store/composable
// owns the actual sort state; RTable is pure UI.
import { useTimeoutFn } from "@vueuse/core";
import { computed, ref, watch } from "vue";
import { useLoadingPhase } from "@/lib/composables/useLoadingPhase";
import RSortHeader from "@/lib/ui/data/RSortHeader/RSortHeader.vue";
import REmptyState from "@/lib/ui/primitives/REmptyState/REmptyState.vue";
import RSkeletonBlock from "@/lib/ui/primitives/RSkeletonBlock/RSkeletonBlock.vue";
import type { RTableProps, RTableSortPayload } from "./types";

defineOptions({ inheritAttrs: false });

const props = withDefaults(defineProps<RTableProps<T>>(), {
  loading: false,
  loadingRows: 6,
  sortKey: null,
  sortDir: "asc",
  emptyIcon: "mdi-inbox-outline",
  emptyMessage: undefined,
  clickableRows: false,
  rowHeight: undefined,
  rowClass: undefined,
  minWidth: undefined,
});

const emit = defineEmits<{
  (e: "update:sort", payload: RTableSortPayload): void;
  (e: "row:click", row: T): void;
}>();

const phase = useLoadingPhase(
  () => props.loading,
  () => props.items.length === 0,
);

const gridTemplate = computed(() =>
  props.columns.map((c) => c.width ?? "minmax(0, 1fr)").join(" "),
);

const gridStyle = computed(() => ({ gridTemplateColumns: gridTemplate.value }));

// Optional horizontal-scroll floor. Without it columns shrink + ellipsis
// to fit (current behaviour). With it, header + body keep this min-width
// and the table scrolls horizontally below it: useful for many-column
// tables on narrow / mobile viewports. Set e.g. `min-width="640px"`.
const resolvedMinWidth = computed<string | undefined>(() => {
  const w = props.minWidth;
  if (w === undefined || w === null || w === "") return undefined;
  return typeof w === "number" ? `${w}px` : w;
});
const scrollStyle = computed(() =>
  resolvedMinWidth.value
    ? { "--r-table-min-w": resolvedMinWidth.value }
    : undefined,
);

// On phones a multi-column grid squashes every cell to an ellipsis. When no
// horizontal-scroll floor is set, each row instead reflows into a stacked
// card on `xs` (the column label becomes a per-cell caption: see <style>).
// Setting `minWidth` opts back into the scrollable table for genuinely
// tabular data (e.g. log lines) where the card treatment would hurt.
const mobileStack = computed(() => resolvedMinWidth.value === undefined);

function rowKey(row: T, idx: number): string | number {
  const key = props.itemKey;
  if (typeof key === "function") return key(row);
  const v = (row as Record<string, unknown>)[key];
  return (v as string | number | undefined) ?? idx;
}

function rowClassFor(row: T): string | undefined {
  const c = props.rowClass;
  return typeof c === "function" ? c(row) : c;
}

// Default cell renderer. Kept in the script (rather than inline in the
// template) so the generic cast doesn't put `<...>` angle brackets inside
// a mustache, which the HTML/Prettier parser misreads as tags.
function cellValue(row: T, key: string): unknown {
  return (row as Record<string, unknown>)[key] ?? "";
}

const rowStyle = computed(() =>
  props.rowHeight ? { height: props.rowHeight } : undefined,
);

// Entrance animation plays once: rows fade + rise in on first paint. After
// it finishes we drop the `--enter` class so re-sorting (which moves, i.e.
// re-inserts, the keyed DOM nodes, restarting CSS animations) doesn't
// replay it. New rows added later simply appear without the flourish.
const hasEntered = ref(false);
// Animation (≈320ms) + max stagger (12 × 24ms) with headroom.
const enter = useTimeoutFn(() => (hasEntered.value = true), 700, {
  immediate: false,
});
watch(
  () => phase.value === "content",
  (showing) => {
    if (showing && !hasEntered.value && !enter.isPending.value) enter.start();
  },
  { immediate: true },
);
</script>

<template>
  <div
    class="r-table"
    :class="{ 'r-table--mobile-stack': mobileStack }"
    role="table"
    v-bind="$attrs"
  >
    <!-- Presentational so rows resolve their role="table" parent (the
         scroll/body divs are layout-only). -->
    <div class="r-table__scroll" :style="scrollStyle" role="presentation">
      <div class="r-table__header" :style="gridStyle" role="row">
        <!-- `header.<key>` adorns a column (e.g. a help button next to
             "Type") beside the sort button rather than inside it. -->
        <RSortHeader
          v-for="col in columns"
          :key="col.key"
          class="r-table__header-cell"
          :label="col.label"
          :sortable="col.sortable"
          :active="sortKey === col.key"
          :dir="sortDir"
          :align="col.align"
          @sort="emit('update:sort', { key: col.key, dir: $event })"
        >
          <template v-if="$slots[`header.${col.key}`]" #append>
            <slot :name="`header.${col.key}`" :column="col" />
          </template>
        </RSortHeader>
      </div>

      <!-- Body: skeletons / real rows / empty state, in that order. -->
      <div class="r-table__body" role="presentation">
        <template v-if="phase === 'skeleton'">
          <div
            v-for="i in loadingRows"
            :key="`skel-${i}`"
            class="r-table__row r-table__row--skeleton"
            :style="[gridStyle, rowStyle ?? {}]"
          >
            <template v-for="col in columns" :key="col.key">
              <div
                class="r-table__cell"
                :class="{
                  'r-table__cell--end': col.align === 'end',
                  'r-table__cell--center': col.align === 'center',
                }"
              >
                <RSkeletonBlock
                  v-if="col.skeletonWidth !== 0"
                  :width="col.skeletonWidth ?? 80"
                  :height="10"
                />
              </div>
            </template>
          </div>
        </template>

        <template v-else-if="phase === 'empty'">
          <REmptyState
            variant="plain"
            size="small"
            :icon="emptyIcon"
            :icon-size="32"
            :title="emptyMessage"
          />
        </template>

        <template v-else-if="phase === 'content'">
          <!-- eslint-disable-next-line vuejs-accessibility/interactive-supports-focus -->
          <div
            v-for="(row, idx) in items"
            :key="rowKey(row, idx)"
            class="r-table__row"
            :class="[
              {
                'r-table__row--clickable': clickableRows,
                'r-table__row--enter': !hasEntered,
              },
              rowClassFor(row),
            ]"
            :style="[
              gridStyle,
              rowStyle ?? {},
              { '--r-table-row-i': Math.min(idx, 12) },
            ]"
            role="row"
            :tabindex="clickableRows ? 0 : -1"
            @click="clickableRows && emit('row:click', row)"
            @keydown.enter.space.self.prevent="
              clickableRows && emit('row:click', row)
            "
          >
            <div
              v-for="col in columns"
              :key="col.key"
              class="r-table__cell"
              :class="{
                'r-table__cell--end': col.align === 'end',
                'r-table__cell--center': col.align === 'center',
                'r-table__cell--no-label': !col.label,
              }"
              role="cell"
            >
              <!-- Caption: hidden on desktop (the header row labels the
                   columns), shown only in the mobile card-stack so each
                   value keeps its context. -->
              <span v-if="col.label" class="r-table__cell-label">
                {{ col.label }}
              </span>
              <slot
                :name="`cell.${col.key}`"
                :row="row"
                :column="col"
                :index="idx"
              >
                {{ cellValue(row, col.key) }}
              </slot>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.r-table {
  border: 1px solid var(--r-color-border);
  border-radius: 10px;
  overflow: hidden;
  background: var(--r-color-bg-elevated);
  display: flex;
  flex-direction: column;
}

/* Horizontal-scroll viewport: header + body scroll together so their
   columns stay aligned. Inert until a `minWidth` is set (the var defaults
   to 0, so the grids just fill the width as before). */
.r-table__scroll {
  overflow-x: auto;
  /* Rows rise 6px as they enter; clipping keeps that from flashing a
     vertical scrollbar, since the table never scrolls vertically itself. */
  overflow-y: hidden;
  scrollbar-width: thin;
}
.r-table__header,
.r-table__body {
  min-width: var(--r-table-min-w, 0);
}

/* ------------------------- Header ------------------------- */
.r-table__header {
  display: grid;
  align-items: center;
  gap: 0 var(--r-space-3);
  padding: 0 var(--r-space-3);
  height: var(--r-list-header-h, 38px);
  background: var(--r-color-surface);
  border-bottom: 1px solid var(--r-color-border);
  backdrop-filter: blur(10px);
}

/* ------------------------- Body --------------------------- */
.r-table__body {
  display: flex;
  flex-direction: column;
}

.r-table__row {
  display: grid;
  align-items: center;
  gap: 0 var(--r-space-3);
  padding: 0 var(--r-space-3);
  height: var(--r-list-row-h, 56px);
  border-bottom: 1px solid var(--r-color-border);
  font-size: 13px;
  color: var(--r-color-fg);
  transition: background var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-table__row:last-child {
  border-bottom: none;
}
.r-table__row:hover {
  background: var(--r-color-surface);
}
.r-table__row--clickable {
  cursor: pointer;
}

/* Entrance: rows fade + rise in on mount, lightly staggered top-to-bottom.
   Keyed rows mean re-sorting moves existing nodes (no replay); only freshly
   mounted rows (initial load, search results) animate. */
.r-table__row--enter {
  animation: r-table-row-in var(--r-motion-med, 320ms) var(--r-motion-ease-out)
    both;
  animation-delay: calc(var(--r-table-row-i, 0) * 24ms);
}
@keyframes r-table-row-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
@media (prefers-reduced-motion: reduce) {
  .r-table__row--enter {
    animation: none;
  }
}

.r-table__cell {
  min-width: 0;
  min-height: 50px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: flex;
  align-items: center;
  gap: var(--r-space-1, 4px);
}
.r-table__cell--end {
  justify-content: flex-end;
}
.r-table__cell--center {
  justify-content: center;
}

/* Per-cell caption: carries the column label into the mobile card-stack.
   Hidden on desktop where the header row already labels each column (and so
   removed from the a11y tree, leaving the header as the single label
   source); the stacked card flips this on and hides the header instead. */
.r-table__cell-label {
  display: none;
}

/* ------------------- Mobile card-stack (xs) ------------------
   A multi-column grid squashes every cell to an ellipsis on a phone. With no
   `minWidth` floor set (`.r-table--mobile-stack`), each row reflows into a
   stacked card: the header hides, every cell becomes a caption/value
   line, and action columns (no label) align their controls to the end.
   Consumers that need the real table keep it by setting `minWidth` (then the
   `__scroll` viewport scrolls horizontally instead). */
html[data-bp~="xs"] .r-table--mobile-stack .r-table__header {
  display: none;
}
html[data-bp~="xs"] .r-table--mobile-stack .r-table__row {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  /* Beat the inline `row-height` (set via the `rowHeight` prop for the
     dense desktop table): a fixed height crushes the stacked cells into
     each other, so the card must always grow to fit its content. */
  height: auto !important;
  padding: 12px var(--r-space-3);
}
html[data-bp~="xs"] .r-table--mobile-stack .r-table__cell {
  height: auto;
  min-height: 0;
  justify-content: space-between;
  gap: var(--r-space-4);
  white-space: normal;
  overflow: visible;
}
/* Action / icon-only columns carry no caption: push their controls to the
   end so they read as the card's row of actions. */
html[data-bp~="xs"] .r-table--mobile-stack .r-table__cell--no-label {
  justify-content: flex-end;
}
html[data-bp~="xs"] .r-table--mobile-stack .r-table__cell-label {
  display: block;
  flex: 0 0 auto;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-xs, 10px);
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.07em;
  text-transform: uppercase;
}
</style>
