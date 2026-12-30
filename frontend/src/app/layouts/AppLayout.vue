<script setup lang="ts">
// AppLayout: top-level v2 shell. Thin orchestrator: owns the background-art
// provider and mounts the visual chrome.
//
//   * BackgroundArt: two-layer blurred backdrop with cross-fade
//   * AppNav: logo · centred tab pill · user menu
//   * GlobalDialogs: emitter-driven dialog + notification stack
//
// Per-ROM action menus are not app-wide: each GameCard owns its own
// `MoreMenu` dropdown on the three-dots button. Right-click is left to
// the browser so "Open in new tab" etc. keep working.
import { defineAsyncComponent, onBeforeUnmount, onMounted, watch } from "vue";
import { useRouter } from "vue-router";
import { provideBackgroundArt } from "@/app/composables/useBackgroundArt";
import { installPermissionsHydration } from "@/app/composables/useCan";
import { useDebugMode } from "@/app/composables/useDebugMode";
import { installGalleryProvenance } from "@/app/composables/useGalleryProvenance";
import { useGamepad } from "@/app/composables/useGamepad";
import { prefetchPlatformIcons } from "@/app/composables/usePlatformIconCache";
import { useSpatialNav } from "@/app/composables/useSpatialNav";
import { installStageActiveClass } from "@/app/composables/useStageActive";
import { installBackMorph } from "@/app/composables/useViewTransition";
import SoundtrackMiniPlayer from "@/app/islands/music/components/MiniPlayer.vue";
import { useStreamingStore } from "@/app/islands/streaming/store";
import AppNav from "@/app/layouts/AppNav.vue";
import BackgroundArt from "@/app/layouts/BackgroundArt.vue";
import BottomNav from "@/app/layouts/BottomNav.vue";
import CrtOverlay from "@/app/layouts/CrtOverlay.vue";
import GlobalDialogs from "@/app/layouts/GlobalDialogs.vue";
import { useGlobalHotkeys } from "@/app/layouts/useGlobalHotkeys";
import { installNotificationInbox } from "@/app/layouts/useNotificationInbox";
import { installOverlayRouteDismiss } from "@/app/layouts/useOverlayRouteDismiss";
import { installPendingAssetSync } from "@/app/layouts/usePendingAssetSync";
import { installScanLifecycle } from "@/app/layouts/useScanLifecycle";
import { installSyncConflictToast } from "@/app/layouts/useSyncConflictToast";
import socket from "@/app/services/socket";
import storeCollections from "@/app/stores/collections";
import storePlatforms from "@/app/stores/platforms";
import storePlaying from "@/app/stores/playing";
import { platformIconSlug } from "@/app/utils/platformIcons";
import { installQueryNavigationGuard } from "@/app/utils/routeQuery";
import { installBreakpointAttribute } from "@/lib/composables/useBreakpoint";
import { useInputModality } from "@/lib/composables/useInputModality";
import { useReducedMotion } from "@/lib/composables/useReducedMotion";

// The server joins a socket to its user's rooms when it connects, so one left
// open across a logout would still get the last user's pushes.
if (socket.connected) socket.disconnect().connect();
installPermissionsHydration();
// Global scan socket → store wiring so `scanning` flips back to false on
// `scan:done` / `scan:done_ko` and `scanStats` keeps ticking from any
// route the user is on (navbar indicator + /scan view consume the same
// store state).
installScanLifecycle();
// Save-sync conflicts reach the user from any route.
installSyncConflictToast();
// Saves and states a player could not hand over reach the server from any
// route, so the next launch screen can offer them.
installPendingAssetSync();
// The navbar badge counts unread notifications on every route.
installNotificationInbox();
// Mirror useBreakpoint() refs onto <html data-bp="…"> so scoped styles
// can branch on viewport via `html[data-bp~="xs"] .foo { … }` instead of
// hardcoding `@media (max-width: …)` values across every SFC.
installBreakpointAttribute();
installStageActiveClass();

// Reduced-motion mode: mirror the flag onto <html> so global CSS can drop
// its heaviest work via `html.r-reduced-motion .foo { … }` (background-art
// blur, cover blur-up, the global animation/transition neutralize). On <html>
// (not the shell root) for the same reason as the theme classes: overlays
// teleport outside the app tree, and this keeps the flag reachable there too.
const { enabled: reducedMotion } = useReducedMotion();
watch(
  reducedMotion,
  (on) => {
    document.documentElement.classList.toggle("r-reduced-motion", on);
  },
  { immediate: true },
);

const collectionsStore = storeCollections();
const platformsStore = storePlatforms();
const streamingStore = useStreamingStore();

const playingStore = storePlaying();

// Developer debug overlay: opt-in via Settings → Developer (per-device).
// Lazily loaded so its chunk (and the vueuse perf hooks it pulls in) is only
// fetched once the toggle is on, keeping it out of the default bundle.
const { enabled: debugEnabled } = useDebugMode();
const DebugOverlay = defineAsyncComponent(
  () => import("@/app/layouts/DebugOverlay.vue"),
);

const { layerA, layerB, activeLayer } = provideBackgroundArt();

const { install: installInputModality } = useInputModality();
const { install: installGamepad } = useGamepad();
const { install: installGlobalHotkeys } = useGlobalHotkeys();
const { install: installSpatialNav } = useSpatialNav();
const router = useRouter();

let removeBackMorph: (() => void) | null = null;
let removeGalleryProvenance: (() => void) | null = null;
let removeOverlayRouteDismiss: (() => void) | null = null;
let removeQueryNavigationGuard: (() => void) | null = null;

onMounted(() => {
  installInputModality();
  installGamepad();
  installGlobalHotkeys();
  installSpatialNav();
  // Dialogs and drawers are mounted above the router view, so nothing else
  // dismisses them when the route changes under them (browser back included).
  removeOverlayRouteDismiss = installOverlayRouteDismiss(router);
  // URL-backed view state must not write into a navigation still in flight.
  removeQueryNavigationGuard = installQueryNavigationGuard(router);
  // Mirror morph: GameDetails cover → destination card on back/navbar/popstate.
  // Forward direction is handled at the source side in GameCard.
  removeBackMorph = installBackMorph(router);
  // Tells GameDetails whether the user clicked through from a gallery, so the
  // prev/next arrows don't step through a list the user has already left.
  removeGalleryProvenance = installGalleryProvenance(router);
  // Hydrate collections (incl. favoriteCollection) so per-ROM favorite
  // state resolves on direct navigation to /rom/:id without going
  // through Home / Collections first. v1 did this in `Main.vue`.
  if (collectionsStore.allCollections.length === 0) {
    void collectionsStore.fetchCollections();
  }
  // Smart collections too, so GameDetails can enrich a ROM's smart-collection
  // tiles (cover mosaic + rom count) on direct navigation instead of falling
  // back to a countless, coverless entry.
  if (collectionsStore.smartCollections.length === 0) {
    void collectionsStore.fetchSmartCollections();
  }
  // Hydrate platforms for the same reason: views like MissingGames,
  // GameDetails, etc. read `platformsStore.get(id)` to resolve a
  // platform's display name and slug. Without this, direct loads of
  // those views in v2 see undefined slugs and icons fall through to
  // `default.ico`. v1 ran this in `Main.vue`; v2's AppLayout owns the
  // same responsibility. Once the store is populated, kick off a
  // background prefetch of every platform's icon so the in-memory
  // blob cache is ready by the time any picker / table renders.
  if (platformsStore.allPlatforms.length === 0) {
    void platformsStore.fetchPlatforms().then(() => {
      prefetchPlatformIcons(
        platformsStore.allPlatforms.map((p) =>
          platformIconSlug(p.slug, p.fs_slug),
        ),
      );
    });
  } else {
    prefetchPlatformIcons(
      platformsStore.allPlatforms.map((p) =>
        platformIconSlug(p.slug, p.fs_slug),
      ),
    );
  }

  // Hydrate the streaming config so `containerForPlatform` resolves and
  // the Play CTA shows on streamable platforms. v1 ran this in `Main.vue`.
  void streamingStore.fetchConfig();
});

onBeforeUnmount(() => {
  removeBackMorph?.();
  removeBackMorph = null;
  removeGalleryProvenance?.();
  removeGalleryProvenance = null;
  removeOverlayRouteDismiss?.();
  removeOverlayRouteDismiss = null;
  removeQueryNavigationGuard?.();
  removeQueryNavigationGuard = null;
  // Drop the root flag so the class doesn't outlive the layout.
  document.documentElement.classList.remove("r-reduced-motion");
});
</script>

<template>
  <div class="r-app-shell">
    <BackgroundArt
      v-if="!playingStore.stageActive"
      :layer-a="layerA"
      :layer-b="layerB"
      :active-layer="activeLayer"
    />

    <div class="r-app-shell__body">
      <AppNav v-if="!playingStore.stageActive" />
      <main id="r-main" class="r-app-shell__main" tabindex="-1">
        <router-view />
      </main>
      <BottomNav v-if="!playingStore.stageActive" />
    </div>

    <GlobalDialogs />
    <SoundtrackMiniPlayer />
    <DebugOverlay v-if="debugEnabled" />
    <CrtOverlay />
  </div>
</template>

<style scoped>
/* The shell flows naturally so the document scrollbar is the single,
   active scrollbar of the app. AppNav is `position: fixed` (defined
   in its own SFC) and main reserves the navbar's height with a top
   padding so content starts right under it.
     · Views that fit within `100vh - --r-nav-h` (GameDetails, with an
       internal panel scroll) generate no document overflow.
     · Views with natural flow (Home, the galleries, Settings, Scan, etc.)
       grow with content and the document scrolls. */
.r-app-shell {
  color: var(--r-color-fg);
  position: relative;
  /* Keep this class unique to the layout: Vue copies the parent scope id onto a
     child's root element, so a route-root section reusing it inherits this. */
  /* `dvh` tracks the mobile visible viewport (address bar shown/hidden).
     `vh` (the large viewport) leaves the app taller than the screen while
     the bar is visible, forcing a second, document-level scroll on top of
     a view's internal scroll. */
  min-height: 100vh;
  min-height: 100dvh;
}

.r-app-shell__body {
  position: relative;
  /* Keeps content clear of a landscape phone's notch. */
  padding-inline: var(--r-safe-l) var(--r-safe-r);
  z-index: 2;
  /* Matches .r-app-shell so the absolutely-positioned BottomNav anchor
     spans the viewport even when the content is shorter than the screen. */
  min-height: 100vh;
  min-height: 100dvh;
}

.r-app-shell__main {
  position: relative;
  padding-top: var(--r-nav-h);
  outline: none;
}

/* On sm-and-down the fixed bottom tab bar (BottomNav) overlays the
   bottom edge: reserve its height (+ safe-area inset) so natural-flow
   views (Home, galleries, Settings, …) can scroll their last content
   clear of the bar. */
html[data-bp~="sm-and-down"] .r-app-shell__main {
  padding-bottom: calc(var(--r-bottom-nav-h) + var(--r-safe-b));
}
</style>
