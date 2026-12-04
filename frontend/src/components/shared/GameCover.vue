<script setup lang="ts">
// GameCover: the single "game cover" art box, shared by every surface
// that shows a rom's cover (gallery GameCard, GameDetails CoverColumn, the
// EmulatorJS / Ruffle player heroes). It owns everything intrinsic to the
// cover and nothing about the surrounding surface:
//   * cover resolution + aspect ratio + object-fit  (useCoverArt)
//   * the <img>, the hover <video> crossfade, and the procedural
//     placeholder when there's no cover                (CoverPlaceholder)
//   * the alt-art "float on transparent" treatment (box3d / physical /
//     miximage): no grey box behind a disc / cartridge
//   * hover spin / hover video + the launch "load" flourish (useCoverAnimation)
//   * the shared-element morph paint for back-navigation
//
// Chrome that belongs to a *surface* (gallery overlay buttons, badges,
// selection checkbox, the player glow) is NOT here, consumers drop it
// into the default slot, which renders on top of the cover.
//
// Sizing: the box is `width: 100%` and derives its height from the active
// cover ratio (`aspect-ratio`). A consumer that needs a fixed footprint
// (GameCard's size tiers / hero) just sets an explicit `height` on this
// element via its own class, that wins over `aspect-ratio`. Radius is a
// `--r-cover-radius` var (defaults to the gallery card radius).
import { useElementHover } from "@vueuse/core";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import CoverPlaceholder from "@/components/shared/CoverPlaceholder.vue";
import { revealedCoverSrcs } from "@/components/shared/coverReveal";
import { useCoverAnimation } from "@/composables/useCoverAnimation";
import {
  useBoxartStyle,
  useCoverArt,
  type BoxartContext,
  type BoxartStyle,
  type CoverArtRom,
} from "@/composables/useCoverArt";
import {
  getCoverRatio,
  setCoverRatio,
} from "@/composables/useGalleryCoverRatios";
import { pendingMorphName } from "@/composables/useViewTransition";
import { RSkeletonBlock } from "@/lib";

// inheritAttrs stays ON (default): consumers pass a `class` (e.g.
// `r-gc__art`, `r-det-cover__art`) that must land on, and merge with,
// the single root box. Vue always merges fallthrough class/style with the
// root's own bindings, so the cover box ends up with both.

interface Props {
  /** The rom whose cover to show (nullable for pre-fetch states). */
  rom: CoverArtRom | null;
  /** Title: used as the `<img>` alt and the placeholder text. */
  title: string;
  /** Identified rom (grid placeholder) vs unmatched (question mark). */
  identified?: boolean;
  /** Explicit cover URL override (preview blobs, external provider art).
   *  Renders as plain box art regardless of the gallery style. */
  coverSrc?: string | null | undefined;
  /** Force a specific boxart style (defaults to the gallery preference). */
  forceStyle?: BoxartStyle | undefined;
  /** The surface this cover renders on, picks up the per-context
   *  boxart-style override (details / play pages). */
  styleContext?: BoxartContext | undefined;
  /** Webp override; falls back to `useWebpSupport`. */
  webp?: boolean | undefined;
  /** External hover/focus state → drives spin + hover video. The surface
   *  that owns interactivity (GameCard) passes this. */
  active?: boolean;
  /** Self-track pointer hover on the cover box → spin/video, for surfaces
   *  whose cover isn't itself interactive (CoverColumn). Listeners are
   *  attached imperatively (decorative motion, no keyboard affordance). */
  hoverMotion?: boolean;
  /** Shared-element morph tag id (paints `view-transition-name:
   *  rom-cover-<id>`). */
  morphId?: number | string | null;
  /** How the morph tag is painted:
   *   - false (default): GATED: only while this id is the pending
   *     back-navigation target. For the many gallery cards, so just the
   *     back-morph destination paints (one name per screen). The forward
   *     source is tagged imperatively by `morphTransition`.
   *   - true: STATIC: always painted. For the single detail/hero cover,
   *     which is the forward-morph DESTINATION (must already carry the
   *     name when the gallery card navigates in) and the back SOURCE. */
  morphStatic?: boolean;
  /** Offer the small cover to 1x screens via `srcset`. Only for slots no
   *  wider than a gallery card, as the small file can be ~140px wide. */
  responsive?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
  identified: true,
  coverSrc: undefined,
  forceStyle: undefined,
  styleContext: undefined,
  webp: undefined,
  active: false,
  hoverMotion: false,
  morphId: null,
  morphStatic: false,
  responsive: false,
});

const emit = defineEmits<{
  /** The rendered image's natural ratio (w / h) once loaded, lets the
   *  gallery's wrapping rows pack by true shape. */
  ratio: [number];
}>();

const art = useCoverArt(() => props.rom, {
  coverSrc: () => props.coverSrc,
  forceStyle: props.forceStyle
    ? () => props.forceStyle as BoxartStyle
    : undefined,
  context: () => props.styleContext,
  webp: () => props.webp,
});

// Keyed on the cover URL, so new art for the same card gets a fresh try.
const failedCoverUrl = ref<string | null | undefined>(undefined);
const imgError = computed(
  () =>
    failedCoverUrl.value !== undefined &&
    failedCoverUrl.value === art.coverUrl.value,
);
const showingImage = computed(
  () =>
    !!(art.coverUrl.value || art.fallbackUrl.value) &&
    !(imgError.value && !art.fallbackUrl.value),
);
const showFallback = computed(() => imgError.value && !!art.fallbackUrl.value);
// Alt-art styles float on a transparent box, but only while a real
// image renders; the placeholder keeps the grey backdrop so its title
// stays legible.
const isAltStyle = computed(
  () => art.style.value !== "cover_path" && showingImage.value,
);

const rootEl = ref<HTMLElement | null>(null);
const imgEl = ref<HTMLImageElement | null>(null);
const videoEl = ref<HTMLVideoElement | null>(null);

// Blur-up "bloom" reveal: the cover paints soft + slightly enlarged and
// snaps into focus the moment its bytes land. `coverLoaded` flips on the
// <img> load event; it resets whenever the active source changes so a
// recycled card (virtual scroll) re-plays the reveal for its new art.
// `coverPainted` lags that fade so the skeleton stays under the image
// instead of uncovering an empty box while it is still transparent.
const coverLoaded = ref(false);
const coverPainted = ref(false);
let paintTimer: number | undefined;
const activeSrc = computed(() =>
  showFallback.value ? art.fallbackUrl.value : art.coverUrl.value,
);
if (activeSrc.value && revealedCoverSrcs.has(activeSrc.value)) {
  coverLoaded.value = true;
  coverPainted.value = true;
}
// Rom id to key the measured ratio under, but ONLY when this is the rom's
// own cover in the gallery's artwork style. With a `coverSrc` override (the
// cover shows a screenshot / marquee / preview blob instead) the measured
// ratio belongs to that image, not the rom's cover. And when this surface
// resolves a different boxart style (per-context override or `forceStyle`),
// its image has a different shape than the gallery's, seeding from the
// rom-id entry would paint the wrong ratio until load, and storing to it
// would corrupt the gallery packer's row heights and the back-nav morph
// seed. In both cases the ratio stays keyed by URL only. The morph still
// uses `props.morphId` directly: unaffected.
const galleryStyle = useBoxartStyle("gallery");
const ratioRomId = computed(() =>
  props.coverSrc || art.style.value !== galleryStyle.value
    ? null
    : props.morphId,
);
// Natural ratio (w / h) of the rendered image. Seeded from the shared
// by-URL cache so a cover measured elsewhere (e.g. the gallery card the
// user just clicked) renders at its true shape immediately, no stretch
// during the morph. Falls back to the style ratio until the image decodes.
const naturalRatio = ref<number | null>(
  getCoverRatio({ url: activeSrc.value, romId: ratioRomId.value }),
);
function measureNaturalRatio() {
  const el = imgEl.value;
  if (el && el.naturalWidth > 0 && el.naturalHeight > 0) {
    const r = el.naturalWidth / el.naturalHeight;
    naturalRatio.value = r;
    setCoverRatio({ url: activeSrc.value, romId: ratioRomId.value }, r);
    emit("ratio", r);
  }
}
watch(activeSrc, (src) => {
  // Seed from the session-seen set: a URL we've already bloomed once skips the
  // reveal so a recycled card doesn't re-flash it (and doesn't pay the blur).
  window.clearTimeout(paintTimer);
  const seen = !!src && revealedCoverSrcs.has(src);
  coverLoaded.value = seen;
  coverPainted.value = seen;
  naturalRatio.value = getCoverRatio({ url: src, romId: ratioRomId.value });
});
function markCoverLoaded() {
  if (coverPainted.value && coverLoaded.value) {
    measureNaturalRatio();
    return;
  }
  coverLoaded.value = true;
  if (activeSrc.value) revealedCoverSrcs.add(activeSrc.value);
  measureNaturalRatio();
  if (coverPainted.value) return;
  window.clearTimeout(paintTimer);
  // Opacity finishes before this. The timer only covers a transition that
  // never emits `transitionend` (reduced motion, or a cached paint).
  paintTimer = window.setTimeout(() => {
    coverPainted.value = true;
  }, 700);
}
function onCoverFadeEnd(event: TransitionEvent) {
  if (event.target !== imgEl.value || event.propertyName !== "opacity") return;
  if (!coverLoaded.value) return;
  window.clearTimeout(paintTimer);
  coverPainted.value = true;
}
const onCoverLoad = () => {
  markCoverLoaded();
};
// True ratio once known, or else the style ratio as a first guess.
const boxRatio = computed(() => naturalRatio.value ?? art.ratio.value);

const selfHover = useElementHover(() =>
  props.hoverMotion ? rootEl.value : null,
);
const coverActive = computed(
  () => props.active || (props.hoverMotion && selfHover.value),
);

const { isVideoPlaying, playLoad } = useCoverAnimation({
  el: imgEl,
  containerEl: rootEl,
  videoEl,
  animateCD: art.animateCD,
  animateCartridge: art.animateCartridge,
  videoUrl: art.videoUrl,
  motionEnabled: art.motionEnabled,
  active: coverActive,
});

const morphStyle = computed(() => {
  if (props.morphId == null) return undefined;
  const name = `rom-cover-${props.morphId}`;
  // Static: the single detail/hero cover always carries the name (forward
  // destination + back source). Gated: gallery cards paint it only when
  // they're the pending back-morph target.
  if (props.morphStatic) return { viewTransitionName: name };
  return pendingMorphName.value === name
    ? { viewTransitionName: name }
    : undefined;
});

onMounted(() => {
  // Already bloomed this URL once this session → skip the reveal on this
  // (recycled) mount, regardless of whether the <img> reports `complete` yet.
  if (activeSrc.value && revealedCoverSrcs.has(activeSrc.value)) {
    coverLoaded.value = true;
    coverPainted.value = true;
    return;
  }
  // A cached cover can already be decoded before the load listener binds,
  // mark it loaded so the reveal still resolves (it bloom-snaps from the
  // soft initial paint instead of getting stuck blurred).
  if (imgEl.value?.complete && imgEl.value.naturalWidth > 0) {
    markCoverLoaded();
  }
});

onBeforeUnmount(() => {
  window.clearTimeout(paintTimer);
});

// Alt art floats on a transparent box; a skeleton would paint a card behind it.
const showCoverSkeleton = computed(
  () => showingImage.value && !isAltStyle.value && !coverPainted.value,
);

defineExpose({
  /** Trigger the one-shot launch flourish (disc drop+spin / cartridge
   *  slot-in). Returns its duration in ms (0 if nothing animates). */
  playLoad,
  /** The cover box DOM node, for the forward view-transition morph. */
  el: () => rootEl.value,
  /** Resolved cover URL (for the background-art highlight). */
  resolvedCover: () => art.coverUrl.value ?? art.fallbackUrl.value,
});
</script>

<template>
  <div
    ref="rootEl"
    class="game-cover"
    :class="{ 'game-cover--alt': isAltStyle }"
    :style="[{ '--r-cover-ratio': boxRatio }, morphStyle]"
  >
    <span v-if="showCoverSkeleton" class="game-cover__skeleton">
      <RSkeletonBlock width="100%" height="100%" rounded="none" />
    </span>
    <img
      v-if="showingImage"
      ref="imgEl"
      :src="
        showFallback
          ? (art.fallbackUrl.value ?? undefined)
          : (art.coverUrl.value ?? undefined)
      "
      :srcset="
        responsive && !showFallback
          ? (art.coverSrcset.value ?? undefined)
          : undefined
      "
      :alt="title"
      :style="{ objectFit: art.objectFit.value }"
      class="game-cover__img"
      :class="{
        'game-cover__img--behind': isVideoPlaying,
        'game-cover__img--pending': !coverLoaded,
        'game-cover__img--reveal': !coverLoaded && art.motionEnabled.value,
      }"
      loading="lazy"
      decoding="async"
      @load="onCoverLoad"
      @error="failedCoverUrl = art.coverUrl.value"
      @transitionend="onCoverFadeEnd"
    />
    <CoverPlaceholder
      v-else
      :name="title"
      :title="title"
      :identified="identified"
    />

    <!-- Hover video (miximage): crossfades over the still mix image. -->
    <video
      v-if="art.videoUrl.value"
      ref="videoEl"
      class="game-cover__video"
      :class="{ 'game-cover__video--playing': isVideoPlaying }"
      :src="art.videoUrl.value ?? undefined"
      loop
      muted
      playsinline
      preload="none"
    />
    <!-- Static miximage frame overlaid on the hover video while it plays
         (matches v1): sits after the <video> so it stacks above it but
         below the surface chrome slot. -->
    <img
      v-if="art.videoUrl.value"
      class="game-cover__video-frame"
      :class="{ 'game-cover__video-frame--playing': isVideoPlaying }"
      src="/assets/default/miximage.png"
      alt=""
      aria-hidden="true"
    />

    <!-- Surface chrome (gallery overlay / badges / glow) renders on top. -->
    <slot />
  </div>
</template>

<style scoped>
.game-cover {
  position: relative;
  width: 100%;
  /* Height derives from the active cover ratio unless the consumer sets
     an explicit `height` (GameCard tiers / hero), which wins. */
  aspect-ratio: var(--r-cover-ratio, 0.6667);
  border-radius: var(--r-cover-radius, var(--r-radius-art));
  overflow: hidden;
  background: var(--r-color-cover-placeholder);
}
/* Alt-art (box3d / physical / miximage) floats on a transparent box. */
.game-cover--alt {
  background: transparent;
}

/* The cover image. (The placeholder's own <img> uses its own class.) */
.game-cover__img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  /* Four motions ride this <img>, each on its own property so they never
     clobber each other: opacity crossfades to the hover video, filter +
     scale drive the blur-up reveal on first paint, the spin owns `transform`
     (set per-frame in useCoverAnimation), and `margin-top` is the
     cartridge/disc slot-in slide (eased here so it composes with the spin). */
  transition:
    opacity 0.35s ease,
    filter 0.6s ease,
    scale 0.65s cubic-bezier(0.22, 1, 0.36, 1),
    margin 0.5s cubic-bezier(0.68, -0.55, 0.265, 1.55);
}
.game-cover__img--behind,
.game-cover__img--pending {
  opacity: 0;
}

/* Fills the cover box. The parent clips it to the cover radius. */
.game-cover__skeleton {
  position: absolute;
  inset: 0;
  display: block;
  pointer-events: none;
}

.game-cover__skeleton :deep(.r-skeleton) {
  display: block;
}

/* Blur-up "bloom": the cover lands soft, a touch oversaturated/bright and
   slightly enlarged (the >1 scale tucks the blur halo behind the box edge),
   then snaps into focus as its bytes arrive. Removing the class transitions
   back to the resting cover above. `scale` is the individual property so it
   composes with the spin's `rotate` and the drop-in's `transform`. */
.game-cover__img--reveal {
  opacity: 0;
  filter: blur(16px) saturate(1.5) brightness(1.12);
  scale: 1.05;
}

@media (prefers-reduced-motion: reduce) {
  /* Keep a gentle opacity fade, drop the blur/scale flourish. */
  .game-cover__img {
    transition: opacity 0.25s ease;
  }
  .game-cover__img--reveal {
    filter: none;
    scale: 1;
  }
}

/* Reduced-motion mode: same treatment as the reduced-motion media block
   above for the bloom. A blur(16px) per cover, ~100 at once on a full grid,
   is expensive on weak GPUs; the covers still fade in, just without the
   blur/scale flourish. */
html.r-reduced-motion .game-cover__img {
  transition: opacity 0.25s ease;
}
html.r-reduced-motion .game-cover__img--reveal {
  filter: none;
  scale: 1;
}

.game-cover__video {
  position: absolute;
  top: 0.75rem;
  left: 0.3rem;
  width: 97%;
  aspect-ratio: 745 / 550;
  object-fit: cover;
  opacity: 0;
  transition: opacity 0.35s ease;
  pointer-events: none;
}
.game-cover__video--playing {
  opacity: 1;
}

.game-cover__video-frame {
  position: absolute;
  top: 0;
  width: 100%;
  object-fit: contain;
  opacity: 0;
  transition: opacity 0.35s ease;
  pointer-events: none;
  transform: scale(1.01);
  filter: hue-rotate(15deg);
}
.game-cover__video-frame--playing {
  opacity: 1;
}
</style>
