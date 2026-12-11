<script setup lang="ts">
// Home dashboard, composed of primitives + feature components. Each
// section is a CardRow with its own tile type in the default slot.
//
// Gamepad / keyboard arrow navigation: the root is registered with
// `useGridNav`, which treats each CardRow track as a row and its children
// as cells. When the input modality flips to `"pad"` (gamepad detected
// or pressed) we autofocus the first cell so the synthetic keys
// dispatched by `useGamepad` have somewhere to go.
import { storeToRefs } from "pinia";
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type {
  RecommendedRomSchema,
  SetupLibraryResponse,
} from "@/__generated__";
import CollectionTile from "@/components/Collections/CollectionTile.vue";
import { GameCard, GameCardSkeleton } from "@/components/GameCard";
import LiveSessionCard from "@/components/Home/LiveSessionCard.vue";
import RecentAchievementCard, {
  type RecentAchievementItem,
} from "@/components/Home/RecentAchievementCard.vue";
import WidgetBar from "@/components/Home/Widgets/WidgetBar.vue";
import PlatformTile from "@/components/Platforms/PlatformTile.vue";
import CardRow from "@/components/shared/CardRow.vue";
import RecommendationReason from "@/components/shared/RecommendationReason.vue";
import { useGridNav } from "@/composables/useGridNav";
import { useLoadingPhase } from "@/composables/useLoadingPhase";
import { useSocketEvent } from "@/composables/useSocketEvent";
import { useUISettings } from "@/composables/useUISettings";
import { useVisiblePoll } from "@/composables/useVisiblePoll";
import { useWebpSupport } from "@/composables/useWebpSupport";
import { RChip, RDivider, RIcon, RSkeletonBlock } from "@/lib";
import { ROUTES } from "@/plugins/router";
import romApi, {
  RECENT_PLAYED_ROMS_LIMIT,
  RECENT_ROMS_LIMIT,
  RECOMMENDED_ROMS_LIMIT,
} from "@/services/api/rom";
import setupApi from "@/services/api/setup";
import storeAuth from "@/stores/auth";
import storeCollections from "@/stores/collections";
import storePlatforms from "@/stores/platforms";
import storeRoms, { type DetailedRom, type SimpleRom } from "@/stores/roms";
import { useStreamingStore } from "@/stores/streaming";
import { collectionCoverList } from "@/utils/collectionCovers";

const { t } = useI18n();

const authStore = storeAuth();
const romsStore = storeRoms();
const platformsStore = storePlatforms();
const collectionsStore = storeCollections();
const { supportsWebp, toWebp } = useWebpSupport();
const {
  showHomeWidgets,
  showRecentRoms,
  showContinuePlaying,
  showRecommendations,
  showPlatforms,
  showCollections,
  showSmartCollections,
  showVirtualCollections,
  virtualCollectionType,
} = useUISettings();

const { recentRoms, continuePlayingRoms } = storeToRefs(romsStore);
const { filledPlatforms, fetchingPlatforms } = storeToRefs(platformsStore);
const {
  allCollections,
  smartCollections,
  virtualCollections,
  favoriteCollection,
  fetchingCollections,
  fetchingSmartCollections,
  fetchingVirtualCollections,
} = storeToRefs(collectionsStore);

const fetchingRecent = ref(false);
const fetchingContinue = ref(false);

// Ranked server-side from the similarity index plus this user's play history,
// so the row is fetched here rather than derived from the store's rails.
const recommendedRoms = ref<RecommendedRomSchema[]>([]);
const fetchingRecommendations = ref(false);

async function loadRecommendations() {
  fetchingRecommendations.value = true;
  try {
    const { data } = await romApi.getRecommendedRoms();
    recommendedRoms.value = data;
  } catch {
    // An unbuilt index, or a library too small to relate anything, is a normal
    // state rather than an error: the row stays hidden.
    recommendedRoms.value = [];
  } finally {
    fetchingRecommendations.value = false;
  }
}

const RECENT_ACHIEVEMENTS_LIMIT = 15;
// Bounds the lookups for a user whose RA history is mostly outside the library.
const RECENT_ACHIEVEMENTS_MAX_BATCHES = 4;
const RA_MEDIA_URL = "https://media.retroachievements.org";
const recentAchievements = ref<RecentAchievementItem[]>([]);

// The path comes from the RA API, so a path that could leave the media host is dropped.
function raMediaUrl(path: string | null | undefined): string | null {
  return path?.startsWith("/") && !path.startsWith("//")
    ? `${RA_MEDIA_URL}${path}`
    : null;
}

// RA progress covers every game the user played on RA, so the newest unlocks
// are kept only for games this user can open in the library.
let achievementsRun = 0;
// Each user refetch replaces the progression object, so lookups are cached across runs.
const romsByRaId = new Map<number, DetailedRom | null>();
async function loadRecentAchievements() {
  const run = ++achievementsRun;
  const unlocks = (authStore.user?.ra_progression?.results ?? [])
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
  const gameIds = [...new Set(unlocks.map((u) => u.gameId))].slice(
    0,
    RECENT_ACHIEVEMENTS_LIMIT * RECENT_ACHIEVEMENTS_MAX_BATCHES,
  );
  let items: RecentAchievementItem[] = [];
  // Games missing from the library drop out, so later batches fill the row.
  for (let i = 0; i < gameIds.length; i += RECENT_ACHIEVEMENTS_LIMIT) {
    const batch = gameIds.slice(i, i + RECENT_ACHIEVEMENTS_LIMIT);
    await Promise.all(
      batch
        .filter((id) => !romsByRaId.has(id))
        .map(async (id) => {
          try {
            const { data } = await romApi.getRomByMetadataProvider({
              field: "ra_id",
              id,
            });
            romsByRaId.set(id, data);
          } catch {
            romsByRaId.set(id, null);
          }
        }),
    );
    if (run !== achievementsRun) return;

    items = [];
    for (const { gameId, game, achievement } of unlocks) {
      if (!romsByRaId.has(gameId)) break;
      const rom = romsByRaId.get(gameId);
      if (!rom) continue;
      const cover = rom.path_cover_large ?? rom.path_cover_small;
      items.push({
        key: `${rom.id}-${achievement.ra_id ?? `${achievement.id}-${achievement.date}`}`,
        title: achievement.title || null,
        badgeUrl: `${RA_MEDIA_URL}/Badge/${achievement.id}.png`,
        iconUrl: raMediaUrl(game.image_icon),
        romId: rom.id,
        romName: rom.name ?? rom.fs_name,
        coverUrl: cover ? toWebp(cover) : rom.url_cover,
      });
      if (items.length === RECENT_ACHIEVEMENTS_LIMIT) break;
    }
    if (items.length === RECENT_ACHIEVEMENTS_LIMIT) break;
  }
  recentAchievements.value = items;
}

watch(() => authStore.user?.ra_progression, loadRecentAchievements, {
  immediate: true,
});
useSocketEvent<{ ok: boolean }>("ra:synced", ({ ok }) => {
  if (ok) void authStore.fetchCurrentUser();
});

/** A row's count, or `undefined` while its list is in flight so the chip does
 *  not read 0 and then jump to the real number. */
function knownCount(
  fetching: boolean,
  list: readonly unknown[],
): number | undefined {
  return fetching && !list.length ? undefined : list.length;
}

// Multiplayer sessions other users are hosting right now. Nothing pushes a
// session start, so the list is polled while the page is open. Only the
// leading fetch forces past the store's freshness window; later ticks defer
// to it so a fetch another surface already made in that window is reused
// instead of duplicated. Hidden entirely when empty.
const streamingStore = useStreamingStore();
const { joinableSessions, isEnabled: streamingEnabled } =
  storeToRefs(streamingStore);
const liveSessions = computed(() =>
  joinableSessions.value.filter((s) => s.rom_id != null),
);
const LIVE_SESSIONS_POLL_MS = 30_000;

function refreshLiveSessions(force = false): void {
  if (!streamingEnabled.value) return;
  void streamingStore.fetchJoinableSessions(force);
}

// Each tick costs a Redis scan plus a ROM lookup per session, which a
// backgrounded tab would spend on a row nobody sees.
const liveSessionsPoll = useVisiblePoll(
  () => refreshLiveSessions(),
  LIVE_SESSIONS_POLL_MS,
  { immediate: false },
);

watch(
  streamingEnabled,
  (enabled) => {
    if (!enabled) {
      liveSessionsPoll.pause();
      return;
    }
    refreshLiveSessions(true);
    liveSessionsPoll.resume();
  },
  { immediate: true },
);

const gridRoot = ref<HTMLElement | null>(null);
useGridNav(gridRoot);

// Flips once every initial request has settled: before a fetch starts, an
// empty store can't tell an empty library from one that hasn't loaded yet.
const initialLoadDone = ref(false);

onMounted(async () => {
  const initialLoads: Promise<unknown>[] = [];

  if (platformsStore.allPlatforms.length === 0) {
    initialLoads.push(platformsStore.fetchPlatforms());
  }
  if (collectionsStore.allCollections.length === 0) {
    initialLoads.push(collectionsStore.fetchCollections());
  }
  if (showSmartCollections.value && smartCollections.value.length === 0) {
    initialLoads.push(collectionsStore.fetchSmartCollections());
  }
  if (showVirtualCollections.value && virtualCollections.value.length === 0) {
    initialLoads.push(
      collectionsStore.fetchVirtualCollections(virtualCollectionType.value),
    );
  }
  if (recentRoms.value.length === 0) {
    fetchingRecent.value = true;
    initialLoads.push(
      romsStore.fetchRecentRoms().finally(() => (fetchingRecent.value = false)),
    );
  }
  if (continuePlayingRoms.value.length === 0) {
    fetchingContinue.value = true;
    initialLoads.push(
      romsStore
        .fetchContinuePlayingRoms()
        .finally(() => (fetchingContinue.value = false)),
    );
  }
  // Not an emptiness signal, so the empty-library decision doesn't wait on it.
  if (showRecommendations.value) {
    void loadRecommendations();
  }

  await Promise.allSettled(initialLoads);
  initialLoadDone.value = true;
});

const hasContent = computed(
  () =>
    recentRoms.value.length > 0 ||
    continuePlayingRoms.value.length > 0 ||
    filledPlatforms.value.length > 0 ||
    allCollections.value.length > 0 ||
    (showSmartCollections.value && smartCollections.value.length > 0) ||
    (showVirtualCollections.value && virtualCollections.value.length > 0),
);

// A store fetch already in flight elsewhere (AppLayout) resolves a second
// caller at once, so its flag has to hold off the empty library too.
const storesFetching = computed(
  () =>
    fetchingPlatforms.value ||
    fetchingCollections.value ||
    fetchingSmartCollections.value ||
    fetchingVirtualCollections.value,
);

// The first list to land with items settles on the sections; the empty
// library waits until every load has come back empty.
const phase = useLoadingPhase(
  () => (!initialLoadDone.value || storesFetching.value) && !hasContent.value,
  () => !hasContent.value,
);

// Filesystem snapshot for the empty state. Shows the user what RomM
// can already see on disk so the "run a scan" CTA isn't a leap of
// faith. Fetched lazily the first time the empty state appears; the
// endpoint requires PLATFORMS_READ scope so we fail silently for
// users without it (the chips just stay hidden).
const libraryInfo = ref<SetupLibraryResponse | null>(null);
const fetchingLibraryInfo = ref(false);

const detectedPlatformCount = computed(
  () => libraryInfo.value?.existing_platforms.length ?? 0,
);
const detectedGameCount = computed(() =>
  (libraryInfo.value?.existing_platforms ?? []).reduce(
    (sum, p) => sum + p.rom_count,
    0,
  ),
);

async function loadLibraryInfo() {
  if (libraryInfo.value || fetchingLibraryInfo.value) return;
  fetchingLibraryInfo.value = true;
  try {
    const { data } = await setupApi.getLibraryInfo();
    libraryInfo.value = data;
  } catch {
    // Endpoint is permission-gated; non-admins fall through silently
    // and the chips just stay hidden.
  } finally {
    fetchingLibraryInfo.value = false;
  }
}

watch(phase, (value) => {
  if (value === "empty") void loadLibraryInfo();
});

// Favorite ROMs, derived from the Favorites collection's rom_ids.
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- false positive: used in <template>; @typescript-eslint+projectService doesn't see Vue templates
const favoriteRoms = computed<SimpleRom[]>(() => {
  const favIds = favoriteCollection.value?.rom_ids ?? [];
  if (!favIds.length) return [];
  const pool = new Map<number, SimpleRom>();
  for (const r of recentRoms.value) pool.set(r.id, r);
  for (const r of continuePlayingRoms.value) pool.set(r.id, r);
  const out: SimpleRom[] = [];
  for (const id of favIds) {
    const hit = pool.get(id);
    if (hit) out.push(hit);
  }
  return out;
});

// Pick a small set of cover URLs to seed the collection tile mosaic.
function collectionCovers(c: {
  path_cover_small?: string | null;
  path_covers_small?: string[];
}): string[] {
  return collectionCoverList(c, toWebp);
}
</script>

<template>
  <div class="r-home">
    <div ref="gridRoot" class="r-home__sections">
      <!-- Empty library state, shown when nothing has been ingested
           yet. Hides every section underneath so the user lands on a
           decision (upload vs scan), not on a row of skeletons. -->
      <section v-if="phase === 'empty'" class="r-home-empty r-asset-fade">
        <div class="r-home-empty__hero">
          <RIcon
            icon="mdi-controller-classic-outline"
            size="72"
            class="r-home-empty__hero-icon"
          />
          <h2 class="r-home-empty__title">
            {{ t("home.empty-headline") }}
          </h2>
          <p class="r-home-empty__hint">{{ t("home.empty-hint") }}</p>

          <!-- Filesystem snapshot, only rendered once /setup/library
               has resolved. Mirrors the chip pair from setup wizard
               step 1 so the user sees the same "RomM detected this on
               disk" telemetry from both entry points. -->
          <div
            v-if="libraryInfo && detectedPlatformCount + detectedGameCount > 0"
            class="r-home-empty__detected r-asset-fade"
          >
            <RChip
              size="small"
              variant="translucent"
              color="primary"
              prepend-icon="mdi-gamepad-variant-outline"
            >
              {{
                t(
                  "home.empty-detected-platforms",
                  { count: detectedPlatformCount },
                  detectedPlatformCount,
                )
              }}
            </RChip>
            <RChip size="small" variant="translucent" prepend-icon="mdi-disc">
              {{
                t(
                  "home.empty-detected-games",
                  { count: detectedGameCount },
                  detectedGameCount,
                )
              }}
            </RChip>
          </div>
        </div>

        <div class="r-home-empty__choices">
          <router-link
            :to="{ name: ROUTES.UPLOAD }"
            class="r-home-empty__choice"
          >
            <div class="r-home-empty__choice-icon">
              <RIcon icon="mdi-cloud-upload-outline" size="40" />
            </div>
            <h3 class="r-home-empty__choice-title">
              {{ t("home.empty-upload-title") }}
            </h3>
            <p class="r-home-empty__choice-desc">
              {{ t("home.empty-upload-desc") }}
            </p>
            <span class="r-home-empty__choice-cta">
              {{ t("home.empty-upload-cta") }}
              <RIcon icon="mdi-arrow-right" size="16" />
            </span>
          </router-link>

          <RDivider vertical class="r-home-empty__divider" />

          <router-link :to="{ name: ROUTES.SCAN }" class="r-home-empty__choice">
            <div class="r-home-empty__choice-icon">
              <RIcon icon="mdi-folder-search-outline" size="40" />
            </div>
            <h3 class="r-home-empty__choice-title">
              {{ t("home.empty-scan-title") }}
            </h3>
            <p class="r-home-empty__choice-desc">
              {{ t("home.empty-scan-desc") }}
            </p>
            <span class="r-home-empty__choice-cta">
              {{ t("home.empty-scan-cta") }}
              <RIcon icon="mdi-arrow-right" size="16" />
            </span>
          </router-link>
        </div>
      </section>

      <template v-else-if="phase !== 'idle'">
        <!-- Widget bar: random pick, library snapshot, future RA widgets.
             Hidden when the master toggle is off; the bar itself also
             drops out when every individual widget is disabled. -->
        <WidgetBar v-if="showHomeWidgets" />

        <!-- Live now: multiplayer streams open to a second player -->
        <CardRow
          v-if="liveSessions.length"
          :title="t('home.live-sessions')"
          :count="liveSessions.length"
        >
          <template #icon>
            <RIcon icon="mdi-access-point" size="20" />
          </template>
          <LiveSessionCard
            v-for="(session, i) in liveSessions"
            :key="`live-${session.container}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :session="session"
            :webp="supportsWebp"
          />
        </CardRow>

        <CardRow
          v-if="recentAchievements.length"
          :title="t('home.recent-achievements')"
          :count="recentAchievements.length"
        >
          <template #icon>
            <RIcon icon="mdi-trophy" size="20" />
          </template>
          <RecentAchievementCard
            v-for="(item, i) in recentAchievements"
            :key="`ach-${item.key}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :item="item"
          />
        </CardRow>

        <!-- Continue playing -->
        <CardRow
          v-if="
            showContinuePlaying &&
            (continuePlayingRoms.length || fetchingContinue)
          "
          :title="t('home.continue-playing')"
          :count="knownCount(fetchingContinue, continuePlayingRoms)"
        >
          <template #icon>
            <RIcon icon="mdi-play" size="20" />
          </template>
          <template v-if="fetchingContinue && !continuePlayingRoms.length">
            <GameCardSkeleton
              v-for="n in RECENT_PLAYED_ROMS_LIMIT"
              :key="`cs-${n}`"
            />
          </template>
          <template v-else>
            <GameCard
              v-for="(rom, i) in continuePlayingRoms"
              :key="`cont-${rom.id}`"
              class="r-card-fade"
              :style="{ '--card-fade-i': i }"
              :rom="rom"
              :webp="supportsWebp"
              :cover-src="rom.screenshot_path"
              cover-pip
            />
          </template>
        </CardRow>

        <!-- Recommended for you -->
        <CardRow
          v-if="
            showRecommendations &&
            (recommendedRoms.length || fetchingRecommendations)
          "
          :title="t('recommendations.for-you')"
          :count="knownCount(fetchingRecommendations, recommendedRoms)"
        >
          <template #icon>
            <RIcon icon="mdi-lightbulb-on-outline" size="20" />
          </template>
          <template v-if="fetchingRecommendations && !recommendedRoms.length">
            <div
              v-for="n in RECOMMENDED_ROMS_LIMIT"
              :key="`fys-${n}`"
              class="r-home__rec"
            >
              <GameCardSkeleton />
              <span class="r-home__rec-caption">
                <RSkeletonBlock width="60%" :height="10" />
              </span>
            </div>
          </template>
          <template v-else>
            <div
              v-for="(item, i) in recommendedRoms"
              :key="`fy-${item.rom.id}`"
              class="r-home__rec"
            >
              <GameCard
                class="r-card-fade"
                :style="{ '--card-fade-i': i }"
                :rom="item.rom"
                :webp="supportsWebp"
              />
              <RecommendationReason
                :reasons="item.reasons"
                :seed-rom-name="item.seed_rom_name"
              />
            </div>
          </template>
        </CardRow>

        <!-- Recently added -->
        <CardRow
          v-if="showRecentRoms"
          :title="t('home.recently-added')"
          :count="knownCount(fetchingRecent, recentRoms)"
        >
          <template #icon>
            <RIcon icon="mdi-shimmer" size="20" />
          </template>
          <template v-if="fetchingRecent && !recentRoms.length">
            <GameCardSkeleton v-for="n in RECENT_ROMS_LIMIT" :key="`rs-${n}`" />
          </template>
          <div v-else-if="!recentRoms.length" class="r-home__empty">
            {{ t("home.no-games-yet") }}
          </div>
          <template v-else>
            <GameCard
              v-for="(rom, i) in recentRoms"
              :key="`rec-${rom.id}`"
              class="r-card-fade"
              :style="{ '--card-fade-i': i }"
              :rom="rom"
              :webp="supportsWebp"
            />
          </template>
        </CardRow>

        <!-- Favorites -->
        <!-- <CardRow
        v-if="favoriteRoms.length"
        title="Favorites"
        :count="favoriteRoms.length"
      >
        <template #icon>
          <RIcon icon="mdi-heart" size="20" />
        </template>
        <GameCard
          v-for="rom in favoriteRoms"
          :key="`fav-${rom.id}`"
          :rom="rom"
          :webp="supportsWebp"
        />
      </CardRow> -->

        <!-- Platforms -->
        <CardRow
          v-if="showPlatforms"
          :title="t('common.platforms')"
          :count="knownCount(fetchingPlatforms, filledPlatforms)"
          gap="16px"
        >
          <template #icon>
            <RIcon icon="mdi-controller" size="20" />
          </template>
          <template v-if="fetchingPlatforms && !filledPlatforms.length">
            <RSkeletonBlock
              v-for="n in 8"
              :key="`ps-${n}`"
              width="150px"
              height="140px"
              rounded="card"
            />
          </template>
          <PlatformTile
            v-for="(p, i) in filledPlatforms"
            v-else
            :id="p.id"
            :key="`plat-${p.id}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :slug="p.slug"
            :fs-slug="p.fs_slug"
            :display-name="p.display_name"
            :rom-count="p.rom_count"
            variant="row"
          />
        </CardRow>

        <!-- Collections -->
        <CardRow
          v-if="
            showCollections && (allCollections.length || fetchingCollections)
          "
          :title="t('common.collections')"
          :count="knownCount(fetchingCollections, allCollections)"
          gap="16px"
        >
          <template #icon>
            <RIcon icon="mdi-bookmark-outline" size="20" />
          </template>
          <CollectionTile
            v-for="(c, i) in allCollections"
            :id="c.id"
            :key="`coll-${c.id}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :to="`/collection/${c.id}`"
            :name="c.name"
            :rom-count="c.rom_count"
            :covers="collectionCovers(c)"
            :is-public="c.is_public ?? false"
            variant="row"
          />
        </CardRow>

        <!-- Smart collections -->
        <CardRow
          v-if="
            showSmartCollections &&
            (smartCollections.length || fetchingSmartCollections)
          "
          :title="t('common.smart-collections')"
          :count="knownCount(fetchingSmartCollections, smartCollections)"
          gap="16px"
        >
          <template #icon>
            <RIcon icon="mdi-flash" size="20" />
          </template>
          <CollectionTile
            v-for="(c, i) in smartCollections"
            :id="c.id"
            :key="`smart-${c.id}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :to="`/collection/smart/${c.id}`"
            :name="c.name"
            :rom-count="c.rom_count"
            :covers="collectionCovers(c)"
            kind="smart"
            :is-public="c.is_public ?? false"
            variant="row"
          />
        </CardRow>

        <!-- Virtual (autogenerated) collections -->
        <CardRow
          v-if="
            showVirtualCollections &&
            (virtualCollections.length || fetchingVirtualCollections)
          "
          :title="t('common.virtual-collections')"
          :count="knownCount(fetchingVirtualCollections, virtualCollections)"
          gap="16px"
        >
          <template #icon>
            <RIcon icon="mdi-bookmark-box" size="20" />
          </template>
          <CollectionTile
            v-for="(c, i) in virtualCollections"
            :id="c.id"
            :key="`virtual-${c.id}`"
            class="r-card-fade"
            :style="{ '--card-fade-i': i }"
            :to="`/collection/virtual/${c.id}`"
            :name="c.name"
            :rom-count="c.rom_count"
            :covers="collectionCovers(c)"
            kind="virtual"
            variant="row"
          />
        </CardRow>
      </template>
    </div>
  </div>
</template>

<style scoped>
.r-home {
  padding-top: calc(var(--r-page-head-band-offset, 0px) + var(--r-space-8));
  padding-bottom: 48px;
}
html[data-bp~="xs"] .r-home {
  padding-top: calc(var(--r-page-head-band-offset, 0px) + var(--r-space-4));
}

.r-home__sections {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.r-home__empty {
  color: var(--r-color-fg-faint);
  font-size: 13px;
  padding: 24px var(--r-row-pad);
}

/* Stacks the cover over its reason caption. The card sets its own width, so
   the column tracks it rather than widening the row's scroll track. */
.r-home__rec {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex-shrink: 0;
}

/* Only the recommended placeholders carry a caption, so only they reserve it
   (RecommendationReason's 10.5px line box at the app's 1.4 line-height). */
.r-home__rec-caption {
  height: 15px;
  display: flex;
  align-items: center;
}

/* ── Empty library state ─────────────────────────────────────────
   Two-step layout: hero (icon + headline + hint) on top, then a
   two-pane "how do you want to add games" panel split by a vertical
   divider. Each pane is a router-link so the whole panel is the hit
   target (no nested buttons). */
.r-home-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--r-space-8);
  padding: var(--r-space-10) var(--r-space-6);
  min-height: 60vh;
  justify-content: center;
}

.r-home-empty__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--r-space-3);
  text-align: center;
  max-width: 560px;
}

.r-home-empty__hero-icon {
  color: var(--r-color-brand-primary);
  filter: drop-shadow(
    0 0 24px color-mix(in srgb, var(--r-color-brand-primary) 35%, transparent)
  );
  margin-bottom: var(--r-space-1);
}

.r-home-empty__title {
  margin: 0;
  font-size: var(--r-font-size-2xl);
  font-weight: var(--r-font-weight-bold);
  color: var(--r-color-fg);
  letter-spacing: -0.01em;
}

.r-home-empty__hint {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-md);
  line-height: var(--r-line-height-relaxed);
}

.r-home-empty__detected {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--r-space-2);
  margin-top: var(--r-space-2);
}

.r-home-empty__choices {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: stretch;
  width: 100%;
  max-width: 880px;
  gap: var(--r-space-6);
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  padding: var(--r-space-6);
}

html[data-bp~="sm-and-down"] .r-home-empty__choices {
  grid-template-columns: minmax(0, 1fr);
  gap: var(--r-space-4);
}
html[data-bp~="sm-and-down"] .r-home-empty__divider {
  display: none;
}

.r-home-empty__divider {
  align-self: stretch;
}

/* Each choice is a router-link rendered as a card. The "feel" is
   close to a primary CTA: brand-tinted halo on hover, the trailing
   chevron in the CTA line nudges right so the click target reads
   actionable without needing a separate <RButton>. */
.r-home-empty__choice {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--r-space-3);
  padding: var(--r-space-5);
  border-radius: var(--r-radius-md);
  text-decoration: none;
  color: inherit;
  background: transparent;
  border: 1px solid transparent;
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    border-color var(--r-motion-fast) var(--r-motion-ease-out),
    transform var(--r-motion-fast) var(--r-motion-ease-out);
}

.r-home-empty__choice:hover,
.r-home-empty__choice:focus-visible {
  background: color-mix(in srgb, var(--r-color-brand-primary) 6%, transparent);
  border-color: color-mix(
    in srgb,
    var(--r-color-brand-primary) 35%,
    transparent
  );
  transform: translateY(-2px);
}

.r-home-empty__choice-icon {
  display: grid;
  place-items: center;
  width: 56px;
  height: 56px;
  border-radius: var(--r-radius-md);
  background: color-mix(in srgb, var(--r-color-brand-primary) 12%, transparent);
  color: var(--r-color-brand-primary);
}

.r-home-empty__choice-title {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}

.r-home-empty__choice-desc {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
  line-height: var(--r-line-height-relaxed);
  flex: 1 1 auto;
}

.r-home-empty__choice-cta {
  display: inline-flex;
  align-items: center;
  gap: var(--r-space-1);
  color: var(--r-color-brand-primary);
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  margin-top: var(--r-space-1);
  transition: gap var(--r-motion-fast) var(--r-motion-ease-out);
}

.r-home-empty__choice:hover .r-home-empty__choice-cta,
.r-home-empty__choice:focus-visible .r-home-empty__choice-cta {
  gap: var(--r-space-2);
}
</style>
