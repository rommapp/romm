<script setup lang="ts">
// RecentAchievementsWidget: the user's newest RetroAchievements unlocks in
// library games, one at a time, with arrows to page through them.
import { computed, nextTick, ref, watch } from "vue";
import type { ComponentPublicInstance, Ref } from "vue";
import { useI18n } from "vue-i18n";
import { useSocketEvent } from "@/app/composables/useSocketEvent";
import { ROUTES } from "@/app/plugins/router";
import romApi from "@/app/services/api/rom";
import storeAuth from "@/app/stores/auth";
import type { SimpleRom } from "@/app/stores/roms";
import { toBrowserLocale } from "@/app/utils";
import { RButton, RImage } from "@/lib";
import { focusFromInput } from "@/lib/utils/autofocus";
import WidgetCard from "./WidgetCard.vue";

defineOptions({ inheritAttrs: false });

interface Unlock {
  key: string;
  title: string;
  badgeUrl: string | null;
  iconUrl: string | null;
  date: string;
  romId: number;
  romName: string;
}

const UNLOCKS_LIMIT = 15;
// Enough games to fill the card when most recent ones are outside the library.
const GAMES_LIMIT = 100;

const { t, locale } = useI18n();
const authStore = storeAuth();

const unlocks = ref<Unlock[]>([]);
const index = ref(0);
const loading = ref(false);
const badgeBroken = ref(false);
const prevBtn = ref<ComponentPublicInstance | null>(null);
const nextBtn = ref<ComponentPublicInstance | null>(null);

const current = computed<Unlock | null>(
  () => unlocks.value[index.value] ?? null,
);
const atStart = computed(() => index.value <= 0);
const atEnd = computed(() => index.value >= unlocks.value.length - 1);

const unlockedOn = computed(() => {
  if (!current.value) return "";
  // RA sends "YYYY-MM-DD HH:MM:SS"; only the day is shown.
  const day = new Date(`${current.value.date.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(day.getTime())) return "";
  return day.toLocaleDateString(toBrowserLocale(locale.value), {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
});

watch(current, () => {
  badgeBroken.value = false;
});

// RA progress covers every game the user played on RA, so the newest unlocks
// are kept only for games this user can open in the library.
let run = 0;
async function load() {
  const thisRun = ++run;
  const earned = (authStore.user?.ra_progression?.results ?? [])
    .flatMap((game) => {
      const gameId = game.rom_ra_id;
      return gameId
        ? game.earned_achievements.map((achievement) => ({
            gameId,
            game,
            achievement,
          }))
        : [];
    })
    .sort((x, y) => y.achievement.date.localeCompare(x.achievement.date));
  const gameIds = [...new Set(earned.map((e) => e.gameId))].slice(
    0,
    GAMES_LIMIT,
  );
  if (!gameIds.length) {
    unlocks.value = [];
    return;
  }

  loading.value = !unlocks.value.length;
  const romsByRaId = new Map<number, SimpleRom>();
  try {
    const { data } = await romApi.getRomsByRaIds(gameIds);
    for (const rom of data.items) {
      if (rom.ra_id && !romsByRaId.has(rom.ra_id)) {
        romsByRaId.set(rom.ra_id, rom);
      }
    }
  } catch {
    // The card is optional, so a failed lookup leaves it hidden.
  }
  if (thisRun !== run) return;

  const items: Unlock[] = [];
  for (const { gameId, game, achievement } of earned) {
    const rom = romsByRaId.get(gameId);
    if (!rom) continue;
    items.push({
      key: `${rom.id}-${achievement.ra_id ?? `n${items.length}`}`,
      title: achievement.title || rom.name || rom.fs_name,
      badgeUrl: achievement.badge_url ?? null,
      iconUrl: game.icon_url ?? null,
      date: achievement.date,
      romId: rom.id,
      romName: rom.name ?? rom.fs_name,
    });
    if (items.length === UNLOCKS_LIMIT) break;
  }
  unlocks.value = items;
  index.value = 0;
  loading.value = false;
}

watch(() => authStore.user?.ra_progression, load, { immediate: true });
useSocketEvent<{ ok: boolean }>("ra:synced", ({ ok }) => {
  if (ok) void authStore.fetchCurrentUser();
});

function btnEl(btn: Ref<ComponentPublicInstance | null>): HTMLElement | null {
  return (btn.value?.$el as HTMLElement | undefined) ?? null;
}

async function step(delta: number) {
  const target = index.value + delta;
  if (target < 0 || target >= unlocks.value.length) return;

  const back = delta < 0;
  const hadFocus = document.activeElement === btnEl(back ? prevBtn : nextBtn);
  index.value = target;

  // Reaching an end disables the arrow that got you there, which pulls focus to
  // <body>; hand it to the arrow that still works.
  if (hadFocus && (back ? atStart.value : atEnd.value)) {
    await nextTick();
    focusFromInput(btnEl(back ? nextBtn : prevBtn));
  }
}
</script>

<template>
  <WidgetCard
    v-if="loading || current"
    :title="t('home.widget-recent-achievements')"
    :loading="loading"
    width="260px"
  >
    <template #action>
      <div class="r-widget-ach__nav">
        <RButton
          ref="prevBtn"
          variant="text"
          size="x-small"
          icon="mdi-chevron-left"
          :disabled="atStart"
          :tooltip="t('home.widget-recent-achievements-prev')"
          :aria-label="t('home.widget-recent-achievements-prev')"
          @click="step(-1)"
        />
        <RButton
          ref="nextBtn"
          variant="text"
          size="x-small"
          icon="mdi-chevron-right"
          :disabled="atEnd"
          :tooltip="t('home.widget-recent-achievements-next')"
          :aria-label="t('home.widget-recent-achievements-next')"
          @click="step(1)"
        />
      </div>
    </template>
    <router-link
      v-if="current"
      class="r-widget-ach__body"
      :to="{
        name: ROUTES.ROM,
        params: { rom: current.romId },
        query: { tab: 'achievements' },
      }"
    >
      <span class="r-widget-ach__badge">
        <RImage
          v-if="current.badgeUrl && !badgeBroken"
          :src="current.badgeUrl"
          alt=""
          width="100%"
          height="100%"
          cover
          @error="badgeBroken = true"
        />
        <i v-else class="mdi mdi-trophy-outline" aria-hidden="true" />
      </span>
      <div class="r-widget-ach__info">
        <div class="r-widget-ach__name">{{ current.title }}</div>
        <div class="r-widget-ach__game">
          <RImage
            v-if="current.iconUrl"
            :src="current.iconUrl"
            alt=""
            width="14px"
            height="14px"
            cover
            class="r-widget-ach__icon"
          />
          <span class="r-widget-ach__game-name">{{ current.romName }}</span>
        </div>
        <div class="r-widget-ach__meta">
          <span>{{ unlockedOn }}</span>
          <span v-if="unlocks.length > 1" class="r-widget-ach__position">
            {{ index + 1 }} / {{ unlocks.length }}
          </span>
        </div>
      </div>
    </router-link>
  </WidgetCard>
</template>

<style scoped>
.r-widget-ach__nav {
  display: flex;
  align-items: center;
  gap: 2px;
}

.r-widget-ach__body {
  display: flex;
  gap: 10px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: inherit;
  text-decoration: none;
  border-radius: var(--r-radius-sm);
}

.r-widget-ach__badge {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 70px;
  height: 70px;
  flex-shrink: 0;
  overflow: hidden;
  border-radius: var(--r-radius-sm);
  background: var(--r-color-surface);
  color: var(--r-color-fg-faint);
  font-size: 28px;
}

.r-widget-ach__info {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.r-widget-ach__name {
  font-size: 12.5px;
  font-weight: var(--r-font-weight-semibold);
  line-height: 1.2;
  color: var(--r-color-fg);
  /* Clamped at 2 lines, like the other widgets, so the rail's heights stay in step. */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}

html:not([data-input="pad"]) .r-widget-ach__body:hover .r-widget-ach__name,
.r-widget-ach__body:focus-visible .r-widget-ach__name {
  color: var(--r-color-brand-primary);
}

.r-widget-ach__game {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  font-size: 11px;
  color: var(--r-color-fg-muted);
}

.r-widget-ach__icon {
  flex-shrink: 0;
  border-radius: 3px;
  overflow: hidden;
}

.r-widget-ach__game-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-widget-ach__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: auto;
  font-size: 11px;
  color: var(--r-color-fg-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.r-widget-ach__position {
  margin-left: auto;
  color: var(--r-color-fg-faint);
}
</style>
