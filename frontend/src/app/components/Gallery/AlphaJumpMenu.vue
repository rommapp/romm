<script setup lang="ts">
// AlphaJumpMenu: jump-to-letter on phones and tablets, where a strip would eat
// into the grid.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { ALPHABET } from "@/app/components/Gallery/useGalleryVirtualItems";
import { useGridNav } from "@/app/composables/useGridNav";
import { RButton, RMenu } from "@/lib";

interface Props {
  available: Set<string>;
  current: string;
  direction: "asc" | "desc";
}

const props = defineProps<Props>();

const emit = defineEmits<{
  (e: "pick", letter: string): void;
}>();

const { t } = useI18n();

// Descending sorts read `@ Z … A #`, the order the gallery scrolls in.
const letters = computed(() =>
  props.direction === "desc" ? [...ALPHABET].reverse() : ALPHABET,
);

const LETTER_SELECTOR = ".alpha-jump__letter:not(:disabled)";
// Opened from a keyboard or pad, start on the current letter so the arrows
// have somewhere to move from.
const INITIAL_FOCUS = [
  ".alpha-jump__letter--current:not(:disabled)",
  LETTER_SELECTOR,
];

const open = ref(false);
const gridEl = ref<HTMLElement | null>(null);
useGridNav(gridEl, { cellSelector: LETTER_SELECTOR });
</script>

<template>
  <RMenu
    v-model="open"
    location="bottom end"
    sheet-on-mobile
    :initial-focus="INITIAL_FOCUS"
  >
    <template #activator="{ props: activatorProps }">
      <RButton
        v-bind="activatorProps"
        variant="outlined"
        surface
        :icon="true"
        rounded="circle"
        class="alpha-jump__btn"
        :aria-label="t('gallery.jump-to-letter')"
      >
        A–Z
      </RButton>
    </template>
    <div
      ref="gridEl"
      class="alpha-jump__grid"
      role="group"
      :aria-label="t('gallery.jump-to-letter')"
    >
      <button
        v-for="l in letters"
        :key="l"
        type="button"
        class="alpha-jump__letter"
        :class="{ 'alpha-jump__letter--current': l === current }"
        :data-letter="l"
        :disabled="!available.has(l)"
        :aria-label="t('gallery.jump-to', { letter: l })"
        @click="available.has(l) && emit('pick', l)"
      >
        {{ l }}
      </button>
    </div>
  </RMenu>
</template>

<style scoped>
.alpha-jump__btn {
  flex: none;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.02em;
}

.alpha-jump__grid {
  display: grid;
  grid-template-columns: repeat(7, var(--r-touch-target));
  justify-content: center;
  gap: var(--r-space-1);
  padding: var(--r-space-2);
  user-select: none;
}

.alpha-jump__letter {
  appearance: none;
  height: var(--r-touch-target);
  background: transparent;
  border: 0;
  border-radius: var(--r-radius-sm);
  font-family: inherit;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-bold);
  line-height: 1;
  color: var(--r-color-fg-muted);
  cursor: pointer;
  transition:
    color var(--r-motion-med) var(--r-motion-ease-out),
    background var(--r-motion-fast) var(--r-motion-ease-out);
}
.alpha-jump__letter:hover:not(:disabled) {
  color: var(--r-color-fg);
  background: var(--r-color-surface);
}
.alpha-jump__letter:disabled {
  color: var(--r-color-fg-faint-hard);
  cursor: default;
}
.alpha-jump__letter--current:not(:disabled) {
  color: var(--r-color-brand-primary);
  background: var(--r-color-surface-hover);
}
</style>
