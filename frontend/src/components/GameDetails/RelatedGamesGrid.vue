<script setup lang="ts">
// RelatedGamesGrid: one labelled grid of related-game tiles from one provider.
//
// Used by both the "Additional content" tab (Expansions / DLC) and the
// "Related" tab (Remakes / Remasters / Similar). Multiple sections per
// tab? Render this component multiple times: one per section. Each
// card is a RelatedGameCard, which owns the per-card cross-reference
// against the local RomM library: so this grid stays a thin renderer.
import type { GogRelatedGame, IGDBRelatedGame } from "@/__generated__";
import RelatedGameCard, {
  type RelatedGameSource,
} from "@/components/GameDetails/RelatedGameCard.vue";

defineOptions({ inheritAttrs: false });

withDefaults(
  defineProps<{
    title?: string;
    items: IGDBRelatedGame[] | GogRelatedGame[];
    source?: RelatedGameSource;
  }>(),
  { title: "", source: "igdb" },
);
</script>

<template>
  <section v-if="items.length" class="r-related">
    <h3 v-if="title" class="r-related__title">
      {{ title }}
    </h3>
    <div class="r-related__grid">
      <RelatedGameCard
        v-for="g in items"
        :key="g.id"
        :game="g"
        :source="source"
      />
    </div>
  </section>
</template>

<style scoped>
.r-related__title {
  margin: 0 0 10px 0;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
}

/* Flex-wrap (not auto-fill grid): GameCard has a fixed 158px width
   and a hard-coded `flex-shrink: 0`, so a `1fr` track would tear the
   layout: the column would compute below 158px on narrow viewports
   and the cards would overflow into the next column. Flex-wrap lets
   each card keep its native width and wrap on the available width
   without inducing a horizontal scrollbar on the overview panel.
   Horizontal padding gives the cover hover-scale (1.05) room to
   render past the leftmost card before the surrounding scroll
   container clips it (it has `overflow-y: auto`, which clips on
   X too per the CSS spec). */
.r-related__grid {
  display: flex;
  flex-wrap: wrap;
  gap: 20px 16px;
  padding: 6px 6px 4px;
}
</style>
