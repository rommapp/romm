<script setup lang="ts">
// GameDetails: artist-mockup layout.
//
// Two-column body: fixed cover column on the left, everything else (header,
// tabs, tab panel) stacked in a flex-1 column on the right. Thin
// orchestrator: data + tab state live here, every visual piece is a
// sub-component under components/GameDetails/.
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteUpdate, useRoute, useRouter } from "vue-router";
import type { RelatedGame, SimilarRomSchema } from "@/__generated__";
import AchievementsTab, {
  type AchievementSource,
} from "@/components/GameDetails/AchievementsTab.vue";
import ArcadeTab from "@/components/GameDetails/ArcadeTab.vue";
import CoverColumn from "@/components/GameDetails/CoverColumn.vue";
import FilesTab from "@/components/GameDetails/FilesTab/FilesTab.vue";
import GameHeader from "@/components/GameDetails/GameHeader.vue";
import type { InfoGridSection } from "@/components/GameDetails/InfoGrid.vue";
import MediaTab from "@/components/GameDetails/MediaTab.vue";
import MetadataTab from "@/components/GameDetails/MetadataTab.vue";
import NotesTab from "@/components/GameDetails/NotesTab.vue";
import OverviewTab from "@/components/GameDetails/OverviewTab.vue";
import PatcherTab from "@/components/GameDetails/PatcherTab.vue";
import PrevNextNav from "@/components/GameDetails/PrevNextNav.vue";
import type { RelatedGameSource } from "@/components/GameDetails/RelatedGameCard.vue";
import SaveDataTab from "@/components/GameDetails/SaveDataTab.vue";
import { type Provider, PROVIDERS } from "@/components/GameDetails/providers";
import DocsTabNav from "@/components/shared/DocsTabNav.vue";
import { useBackgroundArt } from "@/composables/useBackgroundArt";
import { useBreakpoint } from "@/composables/useBreakpoint";
import { useIsAlive } from "@/composables/useIsAlive";
import { usePageTitle } from "@/composables/usePageTitle";
import { useRightStickScroll } from "@/composables/useRightStickScroll";
import { useRomScanRefresh } from "@/composables/useRomScanRefresh";
import { romIdFromRoute, useRouteRom } from "@/composables/useRouteRom";
import { useSnackbar } from "@/composables/useSnackbar";
import { useUISettings } from "@/composables/useUISettings";
import { useWebpSupport } from "@/composables/useWebpSupport";
import { saveDataCounts } from "@/islands/snapshots/utils";
import { useStreamingStore } from "@/islands/streaming/store";
import type { RTabNavItem } from "@/lib";
import romApi from "@/services/api/rom";
import { pendingAssetKinds } from "@/services/pending-asset";
import storeAuth from "@/stores/auth";
import storeRoms from "@/stores/roms";
import { toBrowserLocale } from "@/utils";
import {
  earnedAchievementKeys,
  raAchievementRows,
  steamAchievementRows,
} from "@/utils/achievements";
import { releaseTypeLabel } from "@/utils/releaseTypes";
import { isRomVerified } from "@/utils/romVerification";
import { patchQuery } from "@/utils/routeQuery";
import { formatReleaseDate } from "@/utils/time";

const route = useRoute();
const router = useRouter();
const romsStore = storeRoms();
const authStore = storeAuth();
const streamingStore = useStreamingStore();
const currentRom = useRouteRom();
const { toWebp } = useWebpSupport();
const { showRecommendations } = useUISettings();
const { locale, t } = useI18n();
const { smAndDown } = useBreakpoint();

const setBgArt = useBackgroundArt();

// `/rom/123` to `/rom/456` reuses this component and skips the route's
// `beforeEnter`, so the param update guard below loads the next game.
const panelEl = ref<HTMLElement | null>(null);

// Right stick scrolls the tab panel, D-pad / A move focus across the
// action ribbon, right stick scrolls long tabs (Overview, Achievements)
// without needing to leave the ribbon focus.
useRightStickScroll(panelEl);

// The files badge and every tab read the route's ROM, so the view owns the
// post-scan refetch rather than the Files tab.
useRomScanRefresh();

// The player replaces the document on its way out, taking its toasts with it,
// so progress the browser still holds is announced here.
const snackbar = useSnackbar();
const isAlive = useIsAlive();
watch(
  () => currentRom.value?.id ?? null,
  async (romId, _previous, onCleanup) => {
    if (!romId) return;
    let stale = false;
    onCleanup(() => (stale = true));
    const held = await pendingAssetKinds(romId);
    // The route moved on to another game while the lookup ran.
    if (stale || !isAlive.value) return;
    if (held.has("save")) snackbar.warning(t("play.save-not-synced"));
    if (held.has("state")) snackbar.warning(t("play.state-not-synced"));
  },
  { immediate: true },
);

onBeforeRouteUpdate(async (to, from) => {
  const nextId = romIdFromRoute(to);
  if (nextId === null) return;
  // Cached under its own id, so this page keeps rendering its game until
  // the route commits.
  if (nextId !== romIdFromRoute(from)) {
    try {
      const { data } = await romApi.getRom({ romId: nextId });
      // Re-cache the shown game first so a burst of superseded hops can't
      // evict it before the route commits.
      if (currentRom.value) romsStore.cacheDetailedRom(currentRom.value);
      romsStore.cacheDetailedRom(data);
    } catch (error) {
      console.error(error);
    }
  }
  // The panel is the sole scroll context here, so every navigation resets
  // it, re-entering the same ROM from its own page included.
  panelEl.value?.scrollTo({ top: 0, behavior: "smooth" });
});

// Active tab, URL-persistent via `?tab=`.
const tab = ref<string>((route.query.tab as string) || "overview");
watch(tab, (value) => {
  if (route.query.tab !== value) {
    // The subtab and note belong to the tab being left.
    patchQuery(router, { tab: value, subtab: undefined, note: undefined });
  }
});
watch(
  () => route.query.tab,
  (value) => {
    if (typeof value === "string" && value !== tab.value) {
      tab.value = value;
    }
  },
);

const title = computed(() => {
  const r = currentRom.value;
  if (!r) return "";
  return r.name || r.fs_name_no_ext;
});

usePageTitle(() => title.value);

const platformLabel = computed(() => {
  const r = currentRom.value;
  if (!r) return "";
  return r.platform_custom_name || r.platform_display_name;
});

const releaseDate = computed(() =>
  formatReleaseDate(
    currentRom.value?.metadatum?.first_release_date,
    toBrowserLocale(locale.value),
  ),
);

const genres = computed(() => currentRom.value?.metadatum?.genres ?? []);
const franchises = computed(
  () => currentRom.value?.metadatum?.franchises ?? [],
);
const companies = computed(() => currentRom.value?.metadatum?.companies ?? []);
const publishers = computed(
  () => currentRom.value?.metadatum?.publishers ?? [],
);
const developers = computed(
  () => currentRom.value?.metadatum?.developers ?? [],
);
const collections = computed(
  () => currentRom.value?.metadatum?.collections ?? [],
);

const regions = computed(() => currentRom.value?.regions ?? []);
const languages = computed(() => currentRom.value?.languages ?? []);
const tags = computed(() => currentRom.value?.tags ?? []);
const releaseTypes = computed(() => currentRom.value?.release_types ?? []);

const verified = computed(() =>
  currentRom.value ? isRomVerified(currentRom.value) : false,
);

const coverPath = computed(() => {
  const r = currentRom.value;
  if (!r) return null;
  const path = r.path_cover_large ?? r.path_cover_small ?? null;
  return path ? toWebp(path) : null;
});

const coverFallback = computed(() => currentRom.value?.url_cover ?? null);
const resolvedCover = computed(() => coverPath.value ?? coverFallback.value);

watch(
  resolvedCover,
  (url) => {
    if (url) setBgArt(url);
  },
  { immediate: true },
);

// Fills the store the Join action reads from. Done here rather than in the
// action composable because that one is instantiated per button; navigating
// between ROMs reuses this component, so it re-runs on the id. Forced, since
// this is the page a user acts on: a session that ended in the meantime must
// not still be offered.
watch(
  () => currentRom.value?.id ?? null,
  (romId) => {
    if (romId != null) void streamingStore.fetchJoinableSessions(true);
  },
  { immediate: true },
);

const lastPlayed = computed(() => {
  const ts = currentRom.value?.rom_user?.last_played;
  if (!ts) return null;
  return new Date(ts).toLocaleString();
});

// Companies is a merged developers + publishers list, so show it only when
// both split fields are empty (InfoGrid drops empty sections).
const showMergedCompanies = computed(
  () => publishers.value.length === 0 && developers.value.length === 0,
);
const overviewSections = computed<InfoGridSection[]>(() => [
  { label: t("rom.genres"), items: genres.value, filter: "genres" },
  {
    label: t("rom.release-types"),
    items: releaseTypes.value,
    filter: "releaseTypes",
    itemTitle: (item) => releaseTypeLabel(item, t),
  },
  {
    label: t("rom.developers"),
    items: developers.value,
    filter: "developers",
  },
  {
    label: t("rom.publishers"),
    items: publishers.value,
    filter: "publishers",
  },
  {
    label: t("rom.companies"),
    items: showMergedCompanies.value ? companies.value : [],
    filter: "companies",
  },
  { label: t("rom.franchises"), items: franchises.value, filter: "franchises" },
  {
    label: t("rom.collections"),
    items: collections.value,
    filter: "collections",
  },
]);

const playerCount = computed<string | null>(() => {
  // Untrimmed: the badge's search pivot must match the stored value exactly.
  const pc = currentRom.value?.metadatum?.player_count;
  return pc?.trim() ? pc : null;
});
const userCollections = computed(
  () => currentRom.value?.user_collections ?? [],
);

function providerName(key: Provider["key"]): string {
  return PROVIDERS.find((p) => p.key === key)?.name ?? String(key);
}

// Each provider's set for this ROM, marked with what the auth user has earned.
const achievementSources = computed<AchievementSource[]>(() => {
  const rom = currentRom.value;
  const sources: AchievementSource[] = [];

  const raAchievements = rom?.merged_ra_metadata?.achievements ?? [];
  if (raAchievements.length) {
    const progression = authStore.user?.ra_progression?.results?.find(
      (r) => rom?.ra_id && r.rom_ra_id === rom.ra_id,
    );
    sources.push({
      id: "retroachievements",
      name: providerName("ra_id"),
      rows: raAchievementRows(
        raAchievements,
        earnedAchievementKeys(progression?.earned_achievements ?? []),
      ),
    });
  }

  const steamAchievements = rom?.steam_metadata?.achievements ?? [];
  if (steamAchievements.length) {
    const progression = authStore.user?.steam_progression?.results?.find(
      (r) => rom?.steam_id && r.rom_steam_id === rom.steam_id,
    );
    sources.push({
      id: "steam",
      name: providerName("steam_id"),
      rows: steamAchievementRows(
        steamAchievements,
        progression?.earned_achievements ?? [],
      ),
    });
  }

  return sources;
});
const achievementsTotal = computed(() =>
  achievementSources.value.reduce((sum, s) => sum + s.rows.length, 0),
);
const achievementsEarned = computed(() =>
  achievementSources.value.reduce(
    (sum, s) => sum + s.rows.filter((r) => r.earned).length,
    0,
  ),
);

const igdb = computed(() => currentRom.value?.igdb_metadata ?? null);

// The RomM similar games source: the server-side recommendations index. The
// IGDB source reads `igdb_metadata.similar_games` directly in OverviewTab.
const similarRoms = ref<SimilarRomSchema[]>([]);

// Keyed on the id rather than the ROM: the cached record is replaced wholesale
// by every optimistic mutation, which would blank the grid mid-interaction.
watch(
  [() => currentRom.value?.id, showRecommendations],
  ([romId, enabled], _previous, onCleanup) => {
    similarRoms.value = [];
    if (!romId || !enabled) return;

    const controller = new AbortController();
    onCleanup(() => controller.abort());

    romApi
      .getSimilarRoms({ romId, signal: controller.signal })
      .then(({ data }) => {
        similarRoms.value = data;
      })
      .catch(() => {
        // An unbuilt index, or a library too small to relate anything, is a
        // normal state rather than an error: the section stays hidden.
      });
  },
  { immediate: true },
);
const remakes = computed<RelatedGame[]>(() => igdb.value?.remakes ?? []);
const remasters = computed<RelatedGame[]>(() => igdb.value?.remasters ?? []);
const expansions = computed<RelatedGame[]>(() => igdb.value?.expansions ?? []);
// Prefer IGDB's DLCs, whose covers and links are richer, and fall back to
// GOG's for PC games that IGDB lists no DLCs for.
const dlcs = computed<{
  items: RelatedGame[];
  source: RelatedGameSource;
}>(() => {
  const igdbDlcs = igdb.value?.dlcs ?? [];
  if (igdbDlcs.length) return { items: igdbDlcs, source: "igdb" };
  return { items: currentRom.value?.gog_metadata?.dlcs ?? [], source: "gog" };
});
const ports = computed<RelatedGame[]>(() => igdb.value?.ports ?? []);

const saveDataCount = computed(() => {
  const { saves, states } = saveDataCounts({
    saves: currentRom.value?.user_saves ?? [],
    states: currentRom.value?.user_states ?? [],
    channels: (currentRom.value?.user_channels ?? []).filter((c) => c.is_own),
  });
  return saves + states;
});

const filesCount = computed(() => currentRom.value?.files?.length ?? 0);

// Only a romset Arcade Database matched has arcade details.
const arcadeMetadata = computed(() =>
  currentRom.value?.arcadedb_id ? currentRom.value.arcadedb_metadata : null,
);

// The patcher tab is always available: a base game file can be patched with
// one of the ROM's bundled patch files or with a patch uploaded from disk, so
// users don't have to store patches in the library until they need them.
const tabs = computed<RTabNavItem[]>(() => [
  { id: "overview", label: t("rom.tab-overview") },
  { id: "files", label: t("rom.tab-files"), badge: filesCount.value },
  { id: "media", label: t("rom.media") },
  { id: "notes", label: t("rom.tab-notes") },
  ...(achievementsTotal.value > 0
    ? [
        {
          id: "achievements",
          label: t("rom.tab-achievements"),
          badge: `${achievementsEarned.value}/${achievementsTotal.value}`,
        },
      ]
    : []),
  ...(arcadeMetadata.value ? [{ id: "arcade", label: t("rom.arcade") }] : []),
  {
    id: "save-data",
    label: t("rom.save-data"),
    badge: saveDataCount.value,
  },
  { id: "patcher", label: t("common.patcher") },
  { id: "metadata", label: t("rom.metadata") },
]);

// A `?tab=` this ROM has no tab for shows the overview but stays in the URL,
// so stepping on to a ROM that has the tab opens it again.
const activeTab = computed({
  get: () =>
    tabs.value.some((item) => item.id === tab.value) ? tab.value : "overview",
  set: (value: string) => {
    tab.value = value;
  },
});

// Steam unlocks arrive from a background job after the sync returns, so the
// user loaded at startup can be missing them.
watch(
  activeTab,
  (value) => {
    if (value === "achievements") void authStore.fetchCurrentUser();
  },
  { immediate: true },
);
</script>

<template>
  <section v-if="currentRom" class="r-det">
    <div class="r-det__body">
      <!-- Phones stack the cover above the header, so the prev / next arrows
           flank the cover instead of the title. -->
      <PrevNextNav v-if="smAndDown" :rom-id="currentRom.id">
        <CoverColumn :rom="currentRom" :alt="title" />
      </PrevNextNav>
      <CoverColumn v-else :rom="currentRom" :alt="title" />

      <div class="r-det__info">
        <GameHeader
          :rom="currentRom"
          :title="title"
          :platform-label="platformLabel"
          :release-date="releaseDate"
          :verified="verified"
          :regions="regions"
          :languages="languages"
          :tags="tags"
        />

        <DocsTabNav
          v-model="activeTab"
          class="r-det__tabs"
          :items="tabs"
          :docs="{
            files: 'game-files',
            notes: 'notes',
            achievements: 'achievements',
            'save-data': 'save-data',
            patcher: 'rom-patcher',
          }"
        />

        <div ref="panelEl" class="r-det__panel">
          <OverviewTab
            v-if="activeTab === 'overview'"
            :rom="currentRom"
            :summary="currentRom.summary ?? null"
            :sections="overviewSections"
            :player-count="playerCount"
            :user-collections="userCollections"
            :hltb="currentRom.hltb_metadata"
            :last-played="lastPlayed"
            :revision="currentRom.revision ?? null"
            :version="currentRom.version ?? null"
            :expansions="expansions"
            :dlcs="dlcs.items"
            :dlcs-source="dlcs.source"
            :remakes="remakes"
            :remasters="remasters"
            :ports="ports"
            :similar-roms="similarRoms"
          />
          <FilesTab v-if="activeTab === 'files'" :rom="currentRom" />
          <MediaTab v-if="activeTab === 'media'" :rom="currentRom" />
          <NotesTab v-if="activeTab === 'notes'" :rom="currentRom" />
          <AchievementsTab
            v-if="activeTab === 'achievements'"
            :sources="achievementSources"
          />
          <ArcadeTab
            v-if="activeTab === 'arcade' && arcadeMetadata"
            :metadata="arcadeMetadata"
          />
          <SaveDataTab v-if="activeTab === 'save-data'" :rom="currentRom" />
          <PatcherTab v-if="activeTab === 'patcher'" :rom="currentRom" />
          <MetadataTab v-if="activeTab === 'metadata'" :rom="currentRom" />
        </div>
      </div>
    </div>
  </section>

  <section v-else class="r-det__empty">
    <p>{{ t("rom.loading-rom") }}</p>
  </section>
</template>

<style scoped>
.r-det {
  position: relative;
  /* Fits the main viewport exactly (under the fixed AppNav) so the
     cover + header + tabs stay static and only the tab panel scrolls
     internally. No overflow at the view level → no document scroll
     on details. */
  height: calc(100vh - var(--r-nav-h));
  display: flex;
  flex-direction: column;
  padding-top: 20px;
}

.r-det__topbar {
  position: relative;
  z-index: 2;
  padding: 20px var(--r-row-pad) 0;
}

.r-det__body {
  position: relative;
  z-index: 2;
  flex: 1;
  display: flex;
  /* `stretch` (default) so the info column fills the body height,
     needed so the inner panel can use `flex: 1` + `min-height: 0` to
     scroll. The cover keeps its natural height via `align-self:
     flex-start` declared on CoverColumn itself. */
  align-items: stretch;
  padding: 0 var(--r-row-pad) 32px;
  gap: 52px;
  min-height: 0;
  /* Cap the canvas so the cover + info column stay readable on
     ultrawide displays. Below the cap this is a no-op. */
  max-width: var(--r-page-max-w);
  width: 100%;
  margin-left: auto;
  margin-right: auto;
}

.r-det__info {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  /* Required for the inner panel's `flex: 1` + `overflow-y: auto`
     to compute against this container's height (otherwise flex
     children can't shrink below their intrinsic content size). */
  min-height: 0;
}

.r-det__tabs {
  margin: 14px 0 16px;
}

.r-det__panel {
  /* Sole scroll context within the details view: cover, header and
     tab nav stay frozen, only the active tab's content scrolls.
     `position: relative` lets self-contained tabs (FilesTab) anchor
     an absolutely-positioned root to this panel's visible viewport
     when they want internal scroll instead of the panel's scroll. */
  position: relative;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--r-color-border-strong) transparent;
  margin-top: 10px;
  padding-right: 6px;
}
.r-det__panel::-webkit-scrollbar {
  width: 4px;
}
.r-det__panel::-webkit-scrollbar-thumb {
  background: var(--r-color-border-strong);
  border-radius: 2px;
}

.r-det__empty {
  flex: 1;
  display: grid;
  place-items: center;
  color: var(--r-color-fg-muted);
  font-size: 13px;
}

/* Mobile / small tablet: stack the cover above the info column, and, unlike
   desktop, let the WHOLE view scroll as one document instead of freezing the
   cover/header/tabs and scrolling only the panel. A phone has no room to keep
   half the screen static; the desktop "fixed cover + inner panel scroll"
   layout makes no sense here. So the section grows with its content and the
   AppLayout document scroll takes over (its bottom-nav padding clears the last
   content). Every fixed-height / internal-scroll rule is unwound below. */
html[data-bp~="sm-and-down"] .r-det {
  padding-top: 8px;
  height: auto;
}
html[data-bp~="sm-and-down"] .r-det__body {
  flex-direction: column;
  align-items: stretch;
  gap: 14px;
  padding: 8px var(--r-row-pad) 16px;
  flex: none;
  min-height: 0;
}
html[data-bp~="sm-and-down"] .r-det__info {
  flex: none;
  min-height: 0;
}
html[data-bp~="sm-and-down"] .r-det__panel {
  flex: none;
  min-height: 0;
  height: auto;
  overflow: visible;
  padding-right: 0;
}
html[data-bp~="sm-and-down"] .r-det__tabs {
  margin: 28px 0 12px;
}
</style>
