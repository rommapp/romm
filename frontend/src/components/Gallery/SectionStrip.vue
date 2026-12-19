<script setup lang="ts">
// SectionStrip: the desktop jump bar. Each section's tick sits where it starts
// in the result, so the strip reads like a scrollbar that knows its sections.
import { computed, ref } from "vue";
import type { LetterRange } from "@/composables/useGalleryVirtualItems";
import { moveFocus } from "@/composables/useSpatialNav";
import { arrowInlineStep, isRtl } from "@/utils/direction";

defineOptions({ inheritAttrs: false });

interface Props {
  /** Sections in gallery order, with the positions each spans. */
  ranges: readonly LetterRange[];
  total: number;
  /** The section on screen. */
  current: string;
  /** Display text for a section key. */
  label: (section: string) => string;
  /** The slider's accessible name, such as "Jump to letter". */
  jumpLabel: string;
}

const props = defineProps<Props>();

const emit = defineEmits<{
  (e: "pick", section: string): void;
}>();

const trackEl = ref<HTMLElement | null>(null);
// The section under the pointer, and where on the track it is (0 to 1).
const hover = ref<{ section: string; at: number } | null>(null);
const dragging = ref(false);
const focused = ref(false);

function fraction(position: number): number {
  return props.total > 0 ? position / props.total : 0;
}

const currentIndex = computed(() =>
  Math.max(
    0,
    props.ranges.findIndex((range) => range.letter === props.current),
  ),
);
const currentRange = computed(() => props.ranges[currentIndex.value]);

const bubble = computed(() => {
  if (hover.value) return hover.value;
  const range = currentRange.value;
  if (!focused.value || !range) return null;
  return {
    section: range.letter,
    at: fraction((range.start + range.end) / 2),
  };
});

function sectionAt(clientY: number): { section: string; at: number } | null {
  const track = trackEl.value;
  const last = props.ranges[props.ranges.length - 1];
  if (!track || !last) return null;
  const box = track.getBoundingClientRect();
  const at = Math.min(1, Math.max(0, (clientY - box.top) / box.height));
  const position = at * props.total;
  const range =
    props.ranges.find((r) => position >= r.start && position < r.end) ?? last;
  return { section: range.letter, at };
}

function onPointerMove(event: PointerEvent) {
  const next = sectionAt(event.clientY);
  if (dragging.value && next && next.section !== hover.value?.section) {
    emit("pick", next.section);
  }
  hover.value = next;
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) return;
  trackEl.value?.setPointerCapture(event.pointerId);
  dragging.value = true;
  hover.value = sectionAt(event.clientY);
  if (hover.value) emit("pick", hover.value.section);
}

function onPointerUp(event: PointerEvent) {
  dragging.value = false;
  trackEl.value?.releasePointerCapture(event.pointerId);
  if (event.pointerType !== "mouse") hover.value = null;
}

function onPointerLeave() {
  if (!dragging.value) hover.value = null;
}

// A click focuses the track too; only keyboard and pad focus name the section.
function onFocus() {
  focused.value = !!trackEl.value?.matches(":focus-visible");
}

function pickIndex(index: number) {
  const range =
    props.ranges[Math.min(props.ranges.length - 1, Math.max(0, index))];
  if (range) emit("pick", range.letter);
}

const PAGE_STEP = 5;

function onKeydown(event: KeyboardEvent) {
  const index = currentIndex.value;
  switch (event.key) {
    case "ArrowDown":
      pickIndex(index + 1);
      break;
    case "ArrowUp":
      pickIndex(index - 1);
      break;
    case "PageDown":
      pickIndex(index + PAGE_STEP);
      break;
    case "PageUp":
      pickIndex(index - PAGE_STEP);
      break;
    case "Home":
      pickIndex(0);
      break;
    case "End":
      pickIndex(props.ranges.length - 1);
      break;
    case "ArrowLeft":
    case "ArrowRight":
      // The slider owns the arrows, so it hands the key toward the grid
      // (inline start) back to it itself.
      if (trackEl.value && arrowInlineStep(event.key, trackEl.value) === -1)
        moveFocus(trackEl.value, isRtl(trackEl.value) ? "right" : "left");
      break;
    default:
      return;
  }
  event.preventDefault();
}
</script>

<template>
  <aside v-bind="$attrs" class="section-strip">
    <div
      ref="trackEl"
      class="section-strip__track"
      role="slider"
      tabindex="0"
      aria-orientation="vertical"
      :aria-label="jumpLabel"
      :aria-valuemin="0"
      :aria-valuemax="Math.max(0, ranges.length - 1)"
      :aria-valuenow="currentIndex"
      :aria-valuetext="currentRange ? label(currentRange.letter) : undefined"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="onPointerUp"
      @pointerleave="onPointerLeave"
      @keydown="onKeydown"
      @focus="onFocus"
      @blur="focused = false"
    >
      <!-- The bar stands for the current section's bounds. -->
      <span
        v-for="(range, index) in ranges"
        v-show="index !== currentIndex && index !== currentIndex + 1"
        :key="range.letter"
        class="section-strip__tick"
        :style="{ top: `${fraction(range.start) * 100}%` }"
      />
      <span
        v-if="currentRange"
        class="section-strip__thumb"
        :style="{
          top: `${fraction(currentRange.start) * 100}%`,
          height: `${(fraction(currentRange.end) - fraction(currentRange.start)) * 100}%`,
        }"
      />
      <span
        v-if="bubble"
        class="section-strip__bubble"
        :style="{ top: `${bubble.at * 100}%` }"
        aria-hidden="true"
      >
        {{ label(bubble.section) }}
      </span>
    </div>
  </aside>
</template>

<style scoped>
.section-strip {
  /* Width + edge gap come from the section (`--r-jump-strip-*`). */
  width: var(--r-jump-strip-w, 24px);
  display: flex;
  flex-direction: column;
  padding: var(--r-space-3) 0;
  margin-inline-end: var(--r-jump-strip-gap, 12px);
  user-select: none;
}

.section-strip__track {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
  cursor: pointer;
  touch-action: none;
  border-radius: var(--r-radius-sm);
}
/* The rail the ticks sit on. */
.section-strip__track::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 50%;
  width: 2px;
  transform: translateX(-50%);
  border-radius: 1px;
  background: var(--r-color-surface-hover);
}

.section-strip__tick {
  position: absolute;
  /* physical: centered */
  left: 50%;
  width: 10px;
  height: 2px;
  transform: translate(-50%, -50%);
  border-radius: 1px;
  background: var(--r-color-fg-faint-hard);
  pointer-events: none;
}

/* The section on screen, drawn over the stretch of the rail it covers. */
.section-strip__thumb {
  position: absolute;
  /* physical: centered */
  left: 50%;
  width: 4px;
  min-height: 6px;
  transform: translateX(-50%);
  border-radius: 2px;
  background: var(--r-color-brand-primary);
  pointer-events: none;
  transition:
    top var(--r-motion-fast) var(--r-motion-ease-out),
    height var(--r-motion-fast) var(--r-motion-ease-out);
}

.section-strip__bubble {
  position: absolute;
  inset-inline-end: calc(100% + var(--r-space-2));
  transform: translateY(-50%);
  padding: var(--r-space-1) var(--r-space-3);
  white-space: nowrap;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
  background: var(--r-color-panel);
  border: 1px solid var(--r-color-panel-border);
  border-radius: var(--r-radius-sm);
  box-shadow: 0 4px 16px color-mix(in srgb, black 30%, transparent);
  pointer-events: none;
}

@media (prefers-reduced-motion: reduce) {
  .section-strip__thumb {
    transition: none;
  }
}
</style>
