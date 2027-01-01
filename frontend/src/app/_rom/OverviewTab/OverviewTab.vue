<script setup lang="ts">
// OverviewTab: single landing surface for everything that doesn't get
// its own tab. Top to bottom:
//   1. Summary paragraph
//   2. Last-played and playtime rows, both for this version only (TODO:
//      move into a SaveData tab once it lands)
//   3. Quick facts: PlayerCountBadge + AgeRatingBadges (game-level
//      characteristics, rendered as semantic badges rather than chips)
//   4. RomM Collections: the user's personal collections this ROM
//      lives in, rendered as bookmark-icon chip RouterLinks
//   5. Info grid (Genres / Developers / Publishers / Companies /
//      Franchises / Collections)
//   6. Media: the user's pinned screenshots, artwork and videos (see
//      utils/pinnedMedia), pinned from the Media tab
//   7. HLTB strip
//   8. Related games: a single RCollapsible collapsing all of:
//      Expansions, DLC, Remakes, Remasters, Ports, Similar games.
//
// Status enum + flags (now_playing / backlogged / hidden) and personal
// metrics (rating / difficulty / completion) live in the action ribbon (see
// GameActionButton for status, and MetricMenuButton).
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type {
  RelatedGame,
  RomHLTBMetadata,
  SimilarRomSchema,
  UserCollectionSchema,
} from "@/__generated__";
import type { InfoGridSection } from "@/app/_rom/InfoGrid.vue";
import InfoGrid from "@/app/_rom/InfoGrid.vue";
import AgeRatingBadges from "@/app/_rom/OverviewTab/AgeRatingBadges.vue";
import HLTBStrip from "@/app/_rom/OverviewTab/HLTBStrip.vue";
import PlayerCountBadge from "@/app/_rom/OverviewTab/PlayerCountBadge.vue";
import RelatedGamesGrid from "@/app/_rom/OverviewTab/RelatedGamesGrid.vue";
import SimilarGamesGrid from "@/app/_rom/OverviewTab/SimilarGamesGrid.vue";
import type { RelatedGameSource } from "@/app/_rom/RelatedGameCard.vue";
import { PROVIDERS, providerId } from "@/app/_rom/providers";
import { usePinnedMedia } from "@/app/_rom/usePinnedMedia";
import CollectionTile, {
  type Kind,
} from "@/app/components/Collections/CollectionTile.vue";
import MediaShelf from "@/app/components/GameDetails/MediaShelf.vue";
import { useUISettings } from "@/app/composables/useUISettings";
import storeCollections from "@/app/stores/collections";
import type { DetailedRom } from "@/app/stores/roms";
import { collectionCoverList } from "@/app/utils/collectionCovers";
import { resolvePinnedMedia } from "@/app/utils/pinnedMedia";
import { playTimeLabel } from "@/app/utils/playTime";
import { RButton, RIcon, RSegmentedControl } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  rom: DetailedRom;
  summary: string | null | undefined;
  sections: InfoGridSection[];
  playerCount: string | null;
  userCollections: UserCollectionSchema[];
  hltb: RomHLTBMetadata | null | undefined;
  lastPlayed: string | null;
  revision: string | null;
  version: string | null;
  expansions: RelatedGame[];
  dlcs: RelatedGame[];
  dlcsSource: RelatedGameSource;
  remakes: RelatedGame[];
  remasters: RelatedGame[];
  ports: RelatedGame[];
  similarRoms: SimilarRomSchema[];
}>();

// CSS keeps a bare CR as a space, so CRLF and classic Mac CR both become LF.
const summaryText = computed(() => props.summary?.replace(/\r\n?/g, "\n"));

// The same preference hides the "Recommended for you" row on Home: the
// feature is switched off everywhere at once, not per surface.
const { showRecommendations, similarGamesSource } = useUISettings();

const similarGamesSources = [
  { id: "romm", label: "RomM" },
  { id: "igdb", label: "IGDB" },
];

const igdbSimilarGames = computed(
  () => props.rom.igdb_metadata?.similar_games ?? [],
);
const hasSimilarGames = computed(
  () =>
    showRecommendations.value &&
    (props.similarRoms.length > 0 || igdbSimilarGames.value.length > 0),
);

const visibleSimilarRoms = computed(() =>
  showRecommendations.value ? props.similarRoms : [],
);

const hasAgeRatings = computed(
  () => (props.rom.metadatum?.age_ratings?.length ?? 0) > 0,
);
const hasQuickFacts = computed(
  () => !!props.playerCount || hasAgeRatings.value,
);

// Mirror HLTBStrip's "has anything to show" so the section heading only
// appears alongside the strip (which renders nothing without durations).
const hasHltb = computed(() => {
  const m = props.hltb;
  if (!m) return false;
  return [m.main_story, m.main_plus_extra, m.completionist, m.all_styles].some(
    (v) => (v ?? 0) > 0,
  );
});

// Enrich the slim `{ id, name, is_smart }` user_collections payload from
// the ROM with the full record (cover paths, rom_count) the store already
// holds, so we can render real CollectionTile mosaics instead of stripped
// chips. Smart collections (#3934) resolve from their own store slice and
// route, and carry the "smart" kind so the tile shows its flash badge.
// Falls back to a bare entry if the store is empty (e.g. deep-link before
// the AppLayout fetch resolves).
const { t, locale } = useI18n();

const playtime = computed(() => {
  const ms = props.rom.rom_user?.play_time_ms ?? 0;
  return ms > 0 ? playTimeLabel(ms, locale.value) : null;
});

const collectionsStore = storeCollections();

const pinnedMedia = computed(() => resolvePinnedMedia(props.rom));
const { canPin, isPinned, isCustomized, togglePin, resetPins } = usePinnedMedia(
  () => props.rom,
);

type CollectionTileEntry = {
  id: number;
  key: string;
  name: string;
  rom_count: number;
  covers: string[];
  link: string;
  kind: Kind;
  isPublic: boolean;
};

const userCollectionTiles = computed<CollectionTileEntry[]>(() =>
  props.userCollections.map((c) => {
    const full = c.is_smart
      ? collectionsStore.getSmartCollection(c.id)
      : collectionsStore.getCollection(c.id);

    return {
      id: c.id,
      key: c.is_smart ? `smart-${c.id}` : `regular-${c.id}`,
      name: full?.name ?? c.name,
      rom_count: full?.rom_count ?? 0,
      covers: full ? collectionCoverList(full) : [],
      link: c.is_smart ? `/collection/smart/${c.id}` : `/collection/${c.id}`,
      kind: c.is_smart ? "smart" : "regular",
      isPublic: full?.is_public ?? false,
    };
  }),
);

// Related: show the panel only if at least one section has items.
const hasRelated = computed(
  () =>
    props.expansions.length +
      props.dlcs.length +
      props.remakes.length +
      props.remasters.length +
      props.ports.length +
      Number(hasSimilarGames.value) >
    0,
);

// Attribution: credit the metadata providers that supplied data for this
// ROM (mirrors v1's GameInfo footer). Reuses the PROVIDERS registry so the
// list stays in sync with the Metadata tab; providers without a public URL
// render as plain text.
const dataProviders = computed(() =>
  PROVIDERS.map((p) => {
    const id = providerId(props.rom, p);
    if (id === null) return null;
    return { name: p.name, href: p.url ? p.url(id, props.rom) : null };
  }).filter((e): e is { name: string; href: string | null } => e !== null),
);

// Cover art is credited from the cover URL's host (covers can come from
// sources that aren't in PROVIDERS, e.g. SteamGridDB / Libretro).
const COVER_HOSTS: Record<string, string> = {
  "images.igdb.com": "IGDB",
  "screenscraper.fr": "ScreenScraper",
  "neoclone.screenscraper.fr": "ScreenScraper",
  "cdn.mobygames.com": "MobyGames",
  "cdn2.mobygames.com": "MobyGames",
  "retroachievements.org": "RetroAchievements",
  "media.retroachievements.org": "RetroAchievements",
  "images.launchbox-app.com": "LaunchBox",
  "cdn.steamgriddb.com": "SteamGridDB",
  "cdn2.steamgriddb.com": "SteamGridDB",
  "shared.akamai.steamstatic.com": "Steam",
  "cdn.akamai.steamstatic.com": "Steam",
  "shared.cloudflare.steamstatic.com": "Steam",
  "cdn.cloudflare.steamstatic.com": "Steam",
  "images.gog-statics.com": "GOG",
  "hasheous.org": "Hasheous",
  "infinity.unstable.life": "Flashpoint",
  "howlongtobeat.com": "HowLongToBeat",
  "thumbnails.libretro.com": "Libretro",
  "adb.arcadeitalia.net": "Arcade Database",
  "ifdb.org": "IFDB",
};

const coverSource = computed(() => {
  if (!props.rom.url_cover) return null;
  try {
    return COVER_HOSTS[new URL(props.rom.url_cover).hostname] ?? null;
  } catch {
    return null;
  }
});
</script>

<template>
  <section class="overview-tab">
    <!-- Summary -->
    <p v-if="summaryText" class="overview-tab__summary">{{ summaryText }}</p>

    <!-- Per-ROM fact rows (left-labelled). Revision, Version, Last
         played + the per-game characteristics (Players, Age rating, RomM
         collections) get a row each so each fact can render its own
         semantic widget instead of being flattened to a chip list. -->
    <div
      v-if="
        revision ||
        version ||
        lastPlayed ||
        playtime ||
        hasQuickFacts ||
        userCollectionTiles.length
      "
      class="overview-tab__facts"
    >
      <div v-if="revision" class="overview-tab__row">
        <div class="overview-tab__label">{{ t("rom.revision") }}</div>
        <div class="overview-tab__field">{{ revision }}</div>
      </div>

      <div v-if="version" class="overview-tab__row">
        <div class="overview-tab__label">{{ t("rom.version") }}</div>
        <div class="overview-tab__field">{{ version }}</div>
      </div>

      <div v-if="lastPlayed" class="overview-tab__row">
        <div class="overview-tab__label">{{ t("rom.last-played") }}</div>
        <div class="overview-tab__field">{{ lastPlayed }}</div>
      </div>

      <div v-if="playtime" class="overview-tab__row">
        <div class="overview-tab__label">
          {{ t("settings.playtime-header") }}
        </div>
        <div class="overview-tab__field">{{ playtime }}</div>
      </div>

      <div v-if="playerCount" class="overview-tab__row">
        <div class="overview-tab__label">{{ t("rom.player-count") }}</div>
        <div class="overview-tab__field">
          <PlayerCountBadge :value="playerCount" />
        </div>
      </div>

      <div v-if="hasAgeRatings" class="overview-tab__row">
        <div class="overview-tab__label">{{ t("rom.age-rating") }}</div>
        <div class="overview-tab__field">
          <AgeRatingBadges :rom="rom" />
        </div>
      </div>

      <div
        v-if="userCollectionTiles.length"
        class="overview-tab__row overview-tab__row--tiles"
      >
        <div class="overview-tab__label">
          {{ t("rom.collections", userCollectionTiles.length) }}
        </div>
        <div class="overview-tab__field overview-tab__field--scroll-x">
          <CollectionTile
            v-for="c in userCollectionTiles"
            :id="c.id"
            :key="c.key"
            :to="c.link"
            :name="c.name"
            :rom-count="c.rom_count"
            :covers="c.covers"
            :kind="c.kind"
            :is-public="c.isPublic"
            variant="row"
          />
        </div>
      </div>
    </div>

    <!-- Info grid -->
    <InfoGrid :sections="sections" />

    <!-- Media. Unpinning everything keeps the heading so the reset stays
         reachable. -->
    <div
      v-if="pinnedMedia.length || isCustomized"
      class="overview-tab__section"
    >
      <div class="overview-tab__section-head">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-image-multiple-outline" size="14" />
          {{ t("rom.media") }}
        </h4>
        <RButton
          v-if="isCustomized && canPin"
          variant="text"
          size="x-small"
          prepend-icon="mdi-restore"
          @click="resetPins"
        >
          {{ t("rom.pinned-media-reset") }}
        </RButton>
      </div>
      <MediaShelf
        v-if="pinnedMedia.length"
        :items="pinnedMedia"
        compact
        :is-pinned="isPinned"
        @toggle-pin="togglePin"
      />
      <p v-else class="overview-tab__empty">
        {{ t("rom.pinned-media-empty") }}
      </p>
    </div>

    <!-- HLTB -->
    <div v-if="hasHltb" class="overview-tab__section">
      <h4 class="overview-tab__section-heading">
        <RIcon icon="mdi-clock-outline" size="14" />
        {{ t("rom.how-long-to-beat") }}
      </h4>
      <HLTBStrip :metadata="hltb" />
    </div>

    <!-- Related games: each category gets its own labelled section,
         rendered inline as siblings to the rest of the overview blocks.
         No collapsible wrapper: these sections aren't a distinct
         "surface" the user needs to expand into; they're just more
         metadata, and the empty sections are already hidden by their
         own `v-if`. -->
    <template v-if="hasRelated">
      <div v-if="expansions.length" class="overview-tab__section">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-puzzle-outline" size="14" />
          {{ t("rom.related-expansions") }}
        </h4>
        <RelatedGamesGrid title="" :items="expansions" />
      </div>
      <div v-if="dlcs.length" class="overview-tab__section">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-package-variant-closed" size="14" />
          {{ t("rom.related-dlc") }}
        </h4>
        <RelatedGamesGrid title="" :items="dlcs" :source="dlcsSource" />
      </div>
      <div v-if="remakes.length" class="overview-tab__section">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-refresh" size="14" />
          {{ t("rom.related-remakes") }}
        </h4>
        <RelatedGamesGrid title="" :items="remakes" />
      </div>
      <div v-if="remasters.length" class="overview-tab__section">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-image-auto-adjust" size="14" />
          {{ t("rom.related-remasters") }}
        </h4>
        <RelatedGamesGrid title="" :items="remasters" />
      </div>
      <div v-if="ports.length" class="overview-tab__section">
        <h4 class="overview-tab__section-heading">
          <RIcon icon="mdi-swap-horizontal" size="14" />
          {{ t("rom.related-ports") }}
        </h4>
        <RelatedGamesGrid title="" :items="ports" />
      </div>
      <div v-if="hasSimilarGames" class="overview-tab__section">
        <div class="overview-tab__section-head">
          <h4 class="overview-tab__section-heading">
            <RIcon icon="mdi-shape-outline" size="14" />
            {{ t("recommendations.similar-games") }}
          </h4>
          <RSegmentedControl
            v-model="similarGamesSource"
            class="overview-tab__source"
            :items="similarGamesSources"
            :aria-label="t('recommendations.similar-games')"
            variant="tab"
            size="x-small"
          />
        </div>
        <template v-if="similarGamesSource === 'igdb'">
          <RelatedGamesGrid
            v-if="igdbSimilarGames.length"
            title=""
            :items="igdbSimilarGames"
          />
          <p v-else class="overview-tab__empty">{{ t("common.no-results") }}</p>
        </template>
        <template v-else>
          <SimilarGamesGrid
            v-if="visibleSimilarRoms.length"
            :items="visibleSimilarRoms"
          />
          <p v-else class="overview-tab__empty">{{ t("common.no-results") }}</p>
        </template>
      </div>
    </template>

    <!-- Attribution: credit the metadata + cover-art sources -->
    <div
      v-if="dataProviders.length || coverSource"
      class="overview-tab__attribution"
    >
      <i18n-t
        v-if="dataProviders.length"
        keypath="rom.data-provided-by"
        tag="div"
      >
        <template #sources>
          <template v-for="(source, index) in dataProviders" :key="source.name"
            ><span v-if="index > 0">{{
              index === dataProviders.length - 1 ? ` ${t("common.and")} ` : ", "
            }}</span
            ><a
              v-if="source.href"
              class="overview-tab__attribution-link"
              :href="source.href"
              target="_blank"
              rel="noopener"
              >{{ source.name }}</a
            ><span v-else>{{ source.name }}</span></template
          >
        </template>
      </i18n-t>
      <i18n-t v-if="coverSource" keypath="rom.cover-art-provided-by" tag="div">
        <template #source>
          <span>{{ coverSource }}</span>
        </template>
      </i18n-t>
    </div>
  </section>
</template>

<style scoped>
.overview-tab {
  display: flex;
  flex-direction: column;
  gap: 30px;
}

.overview-tab__summary {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--r-color-fg-secondary);
  white-space: pre-line;
  margin: 0;
}
.overview-tab__summary--muted {
  font-style: italic;
  color: var(--r-color-fg-muted);
}

/* Left-labelled fact rows. Each row pairs a 120-px uppercase eyebrow
   label with a content cell on the right, so single-value widgets
   (Last played, Players badge, Age rating badges, RomM collections)
   stay aligned in a column without forcing every row through the
   InfoGrid chip styling. */
.overview-tab__facts {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.overview-tab__row {
  display: flex;
  align-items: center;
  gap: 16px;
}
.overview-tab__label {
  width: 120px;
  flex-shrink: 0;
  font-size: 10.5px;
  font-weight: var(--r-font-weight-bold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--r-color-fg-faint);
}
.overview-tab__field {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 12px;
}
.overview-tab__field--chips {
  flex-wrap: wrap;
  gap: 6px;
}
.overview-tab__muted {
  color: var(--r-color-fg-faint);
  font-style: italic;
}

/* Tile-row variant: the eyebrow pins to the top of the tile column
   (instead of centring through the ~190px-tall CollectionTile) so the
   label hovers over the mosaic rather than drifting halfway down it.
   Vertical padding on the scroll container gives the hover-pop
   (CollectionTile's scale + elevated shadow) room to render
   before the scroll container clips it; `overflow-x: auto` also
   clips on Y per the CSS spec, so without this the shadow and
   lifted edge get sheared off. */
.overview-tab__row--tiles {
  align-items: flex-start;
}
.overview-tab__row--tiles .overview-tab__label {
  padding-top: 8px;
}
.overview-tab__field--scroll-x {
  flex-wrap: nowrap;
  gap: 18px;
  padding: 6px 4px 10px;
  overflow-x: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--r-color-border-strong) transparent;
}
.overview-tab__field--scroll-x::-webkit-scrollbar {
  height: 6px;
}
.overview-tab__field--scroll-x::-webkit-scrollbar-thumb {
  background: var(--r-color-border-strong);
  border-radius: 3px;
}

/* Labelled overview section (screenshots, HLTB, each related-games
   category), a heading + its content as a sibling block in the overview
   flex column; the outer column's `gap: 30px` provides separation. */
.overview-tab__section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.overview-tab__section-heading {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
}

.overview-tab__section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.overview-tab__source {
  flex-shrink: 0;
}

.overview-tab__empty {
  margin: 0;
  font-size: 13px;
  color: var(--r-color-fg-muted);
}

/* Attribution: a quiet, italic credits footer for the metadata and
   cover-art sources. */
.overview-tab__attribution {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11.5px;
  font-style: italic;
  line-height: 1.6;
  color: var(--r-color-fg-faint);
}
.overview-tab__attribution-link {
  color: inherit;
  text-decoration: underline;
  text-decoration-color: var(--r-color-border-strong);
  text-underline-offset: 2px;
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.overview-tab__attribution-link:hover {
  color: var(--r-color-fg-secondary);
}
</style>
