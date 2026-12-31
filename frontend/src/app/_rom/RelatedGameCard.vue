<script setup lang="ts">
// RelatedGameCard: single card in the related-games strip.
//
// Reuses the gallery's GameCard in `static` mode so the cover art,
// hover-lift, label-truncation and tooltip-on-hover read identically
// to every other game cover in the app. The action overlay, rating
// chip, status badge, platform icon and gallery-selection chrome are
// all suppressed by `static + showPlatformIcon=false`, we only want
// "a tile that looks like a game".
//
// Provider → RomM cross-reference (per v1's
// `frontend/src/components/common/Game/Card/Related.vue`): on mount
// the card asks the backend whether the provider id resolves to a local
// ROM. If it does, the click jumps to the internal detail page via
// the router; otherwise the click opens the provider's game page in a new
// tab so the user can still reach metadata for games they don't own.
import { computed, onMounted, ref, useId } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import type {
  RelatedGame,
  RomMetadataSchema,
  RomUserSchema,
} from "@/__generated__";
import { gogStoreSearchUrl, PROVIDERS } from "@/app/_rom/providers";
import GameCard from "@/app/components/GameCard/GameCard.vue";
import romApi from "@/app/services/api/rom";
import type { SimpleRom } from "@/app/stores/roms";
import { RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

export type RelatedGameSource = "igdb" | "gog";

const props = withDefaults(
  defineProps<{
    game: RelatedGame;
    source?: RelatedGameSource;
  }>(),
  { source: "igdb" },
);

const EXTERNAL_URL: Record<RelatedGameSource, (game: RelatedGame) => string> = {
  igdb: (game) => `https://www.igdb.com/games/${game.slug}`,
  // A GOG product without a store page has no slug, so the store is searched.
  gog: (game) =>
    game.slug
      ? `https://www.gog.com/en/game/${game.slug}`
      : gogStoreSearchUrl(game.name),
};

const { t } = useI18n();
const router = useRouter();
const romId = ref<number | null>(null);
const inLibrary = computed(() => romId.value !== null);
// The external tag waits for the lookup, so it never flashes on an owned game.
const lookupDone = ref(false);
const isExternal = computed(() => lookupDone.value && !inLibrary.value);
const externalTagId = useId();
const providerName = computed(
  () => PROVIDERS.find((p) => p.key === `${props.source}_id`)?.name ?? "",
);

onMounted(async () => {
  try {
    const res = await romApi.getRomByMetadataProvider({
      field: `${props.source}_id`,
      id: props.game.id,
    });
    romId.value = res.data.id;
  } catch {
    // Stay on the external fallback: the game isn't in the local
    // library, or the endpoint denied the lookup.
  } finally {
    lookupDone.value = true;
  }
});

// Minimal SimpleRom satisfying the GameCard prop contract. id=0 marks
// it as synthetic, GameCard skips view-transition wiring and the
// router-link href. `static + showPlatformIcon=false` means every
// other field that could read off the rom is gated behind a v-if and
// never accessed, so the empty defaults are safe.
const EMPTY_METADATA: RomMetadataSchema = {
  rom_id: 0,
  genres: [],
  franchises: [],
  collections: [],
  companies: [],
  publishers: [],
  developers: [],
  game_modes: [],
  age_ratings: [],
  player_count: null,
  first_release_date: null,
  average_rating: null,
};
const EMPTY_USER: RomUserSchema = {
  id: 0,
  user_id: 0,
  rom_id: 0,
  created_at: "",
  updated_at: "",
  last_played: null,
  is_main_sibling: false,
  backlogged: false,
  now_playing: false,
  hidden: false,
  rating: 0,
  difficulty: 0,
  completion: 0,
  play_time_ms: 0,
  status: null,
  pinned_media: null,
};

const syntheticRom = computed<SimpleRom>(() => ({
  id: 0,
  igdb_id: props.source === "igdb" ? props.game.id : null,
  sgdb_id: null,
  moby_id: null,
  ss_id: null,
  ra_id: null,
  launchbox_id: null,
  hasheous_id: null,
  tgdb_id: null,
  flashpoint_id: null,
  hltb_id: null,
  demozoo_id: null,
  pouet_id: null,
  csdb_id: null,
  steam_id: null,
  gog_id: props.source === "gog" ? props.game.id : null,
  arcadedb_id: null,
  ifdb_id: null,
  gamelist_id: null,
  libretro_id: null,
  platform_id: 0,
  platform_slug: "",
  platform_fs_slug: "",
  platform_custom_name: null,
  platform_display_name: "",
  fs_name: props.game.name,
  fs_name_no_tags: props.game.name,
  fs_name_no_ext: props.game.name,
  fs_extension: "",
  fs_path: "",
  fs_size_bytes: 0,
  name: props.game.name,
  name_sort_key: props.game.name,
  slug: props.game.slug,
  summary: null,
  alternative_names: [],
  youtube_video_id: null,
  metadatum: EMPTY_METADATA,
  igdb_metadata: null,
  moby_metadata: null,
  ss_metadata: null,
  sgdb_metadata: null,
  launchbox_metadata: null,
  hasheous_metadata: null,
  flashpoint_metadata: null,
  hltb_metadata: null,
  demozoo_metadata: null,
  pouet_metadata: null,
  csdb_metadata: null,
  steam_metadata: null,
  gog_metadata: null,
  arcadedb_metadata: null,
  ifdb_metadata: null,
  gamelist_metadata: null,
  manual_metadata: null,
  path_cover_small: null,
  path_cover_large: null,
  url_cover: props.game.cover_url ?? null,
  has_manual: false,
  has_soundtrack: false,
  path_manual: null,
  url_manual: null,
  path_video: null,
  media_urls: {},
  is_unidentified: false,
  is_identified: false,
  revision: null,
  version: null,
  regions: [],
  languages: [],
  tags: [],
  release_types: [],
  crc_hash: null,
  md5_hash: null,
  sha1_hash: null,
  ra_hash: null,
  title_id: null,
  save_target: null,
  save_target_layout: null,
  has_simple_single_file: false,
  has_nested_single_file: false,
  has_multiple_files: false,
  is_easyrpg_game: false,
  has_jsdos_bundle: false,
  has_if_story: false,
  full_path: "",
  created_at: "",
  updated_at: "",
  missing_from_fs: false,
  is_physical: false,
  is_metadata_only: false,
  has_file_on_disk: false,
  upc: null,
  has_notes: false,
  files: [],
  sibling_roms: [],
  rom_user: EMPTY_USER,
  merged_screenshots: [],
  merged_ra_metadata: null,
}));

// Static-mode GameCard emits @click for the consumer. Resolve the
// destination based on the provider → RomM lookup result.
function onClick(e: MouseEvent) {
  if (inLibrary.value) {
    void router.push(`/rom/${romId.value}`);
    return;
  }
  // Open the external link in a new tab, which keeps the current
  // ROM's detail view so the user doesn't lose context.
  const url = EXTERNAL_URL[props.source](props.game);
  window.open(url, "_blank", "noopener,noreferrer");
  // The static-mode keyboard activator (`onStaticKeydown`) hands us a
  // KeyboardEvent cast to MouseEvent, both go through the same path.
  void e;
}
</script>

<template>
  <GameCard
    :rom="syntheticRom"
    static
    :show-platform-icon="false"
    :cover-src="game.cover_url"
    :aria-describedby="isExternal ? externalTagId : undefined"
    @click="onClick"
  >
    <!-- "Owned" tag at the top of the cover, signals the game is
         already in the user's library. Mirrors the top-left chip
         pattern v1 used for the related-game `type` overlay (DLC /
         Remake / …) so the visual rhythm matches across the app. -->
    <template v-if="inLibrary" #overlay>
      <span class="related-card__tag related-card__tag--owned">
        <RIcon icon="mdi-check" size="11" />
        {{ t("common.owned") }}
      </span>
    </template>
    <template v-else-if="isExternal" #overlay>
      <span
        :id="externalTagId"
        class="related-card__tag related-card__tag--external"
        role="img"
        :aria-label="t('common.open-item', { name: providerName })"
      >
        <RIcon icon="mdi-open-in-new" size="11" />
        {{ providerName }}
      </span>
    </template>
  </GameCard>
</template>

<style scoped>
/* GameCard's `#overlay` slot container is itself absolutely anchored
   top-right; we re-anchor it to the top-left so the tag
   lives in the same corner v1's related-game `type` chip used to,
   keeping the visual rhythm consistent across the app. */
:deep(.r-gc__overlay-slot) {
  right: auto;
  left: 6px;
}

/* Slight blur on the background so the tag composites cleanly over bright
   cover art. */
.related-card__tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px 2px 5px;
  border-radius: var(--r-radius-chip);
  font-size: 9.5px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.06em;
  text-transform: uppercase;
  backdrop-filter: blur(4px);
  box-shadow: 0 1px 4px color-mix(in srgb, black 45%, transparent);
}

.related-card__tag--owned {
  background: var(--r-color-brand-primary-solid);
  color: var(--r-color-brand-on-primary);
}

.related-card__tag--external {
  background: var(--r-color-overlay-scrim-strong);
  color: var(--r-color-overlay-fg);
}
</style>
