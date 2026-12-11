<script setup lang="ts">
// RecentAchievementCard: one RetroAchievements unlock on Home. The art is the
// badge, the small mark is the game's RA icon, and a click opens the game's
// Achievements tab.
import { ref } from "vue";
import { useRouter } from "vue-router";
import { useBackgroundArt } from "@/composables/useBackgroundArt";
import { RImage, RSkeletonBlock } from "@/lib";
import { ROUTES } from "@/plugins/router";

export interface RecentAchievementItem {
  key: string;
  title: string | null;
  badgeUrl: string;
  iconUrl: string | null;
  romId: number;
  romName: string;
  coverUrl: string | null;
}

const props = defineProps<{ item: RecentAchievementItem }>();

const router = useRouter();
const setBgArt = useBackgroundArt();
const badgeBroken = ref(false);
const iconBroken = ref(false);

function onHighlight() {
  if (props.item.coverUrl) setBgArt(props.item.coverUrl);
}

function open() {
  void router.push({
    name: ROUTES.ROM,
    params: { rom: props.item.romId },
    query: { tab: "achievements" },
  });
}
</script>

<template>
  <button
    type="button"
    class="r-ach-card"
    :data-focus-key="`ach-recent-${item.key}`"
    :aria-label="item.title ? `${item.title}, ${item.romName}` : item.romName"
    @click="open"
    @mouseenter="onHighlight"
    @focus="onHighlight"
  >
    <span class="r-ach-card__art">
      <span v-if="!badgeBroken" class="r-ach-card__badge">
        <RImage
          :src="item.badgeUrl"
          alt=""
          width="100%"
          height="100%"
          contain
          @error="badgeBroken = true"
        >
          <template #loading>
            <RSkeletonBlock width="100%" height="100%" rounded="lg" />
          </template>
        </RImage>
      </span>
      <span v-if="item.iconUrl && !iconBroken" class="r-ach-card__game-icon">
        <RImage
          :src="item.iconUrl"
          alt=""
          width="100%"
          height="100%"
          cover
          @error="iconBroken = true"
        />
      </span>
    </span>
    <span v-if="item.title" class="r-ach-card__title">{{ item.title }}</span>
    <span class="r-ach-card__game">{{ item.romName }}</span>
  </button>
</template>

<style scoped>
.r-ach-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  width: 150px;
  flex-shrink: 0;
  padding: 0;
  border: 0;
  background: none;
  color: var(--r-color-fg);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.r-ach-card__art {
  position: relative;
  width: 100%;
  aspect-ratio: 1;
  overflow: hidden;
  border-radius: var(--r-radius-lg);
  background: var(--r-color-surface);
  box-shadow: var(--r-elev-1);
  transition: transform var(--r-motion-fast);
}

.r-ach-card__badge {
  position: absolute;
  inset: 11%;
}

.r-ach-card__game-icon {
  position: absolute;
  right: 8px;
  bottom: 8px;
  width: 36px;
  height: 36px;
  overflow: hidden;
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg);
  box-shadow: 0 0 0 1px var(--r-color-border);
}

html:not([data-input="pad"]) .r-ach-card:hover .r-ach-card__art,
.r-ach-card:focus-visible .r-ach-card__art {
  transform: scale(1.05);
}

.r-ach-card:focus-visible {
  outline: none;
}

.r-ach-card:focus-visible .r-ach-card__art {
  box-shadow:
    var(--r-elev-3),
    0 0 0 2px var(--r-color-brand-primary);
}

.r-ach-card__title {
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  line-height: 1.3;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
}

.r-ach-card__game {
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
</style>
