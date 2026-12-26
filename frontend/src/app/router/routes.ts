// Route Registry
//
// Lazy-imported view components keyed by route name. The main router
// (src/app/plugins/router.ts) looks each route up here; a name without an entry
// falls through to `notFoundComponent`.
import type { Component } from "vue";
import { ROUTES, type RouteName } from "@/app/plugins/routeNames";

export type RouteViewLoader = () => Promise<Component>;

// Rendered for the catch-all route and for any route name that reaches
// `routeComponent` without an entry below.
export const notFoundComponent: RouteViewLoader = () =>
  import("@/app/_not-found/NotFound.vue");

export const routeComponents: Partial<Record<RouteName, RouteViewLoader>> = {
  [ROUTES.HOME]: () => import("@/app/_home/Home.vue"),
  [ROUTES.ACTIVITY]: () => import("@/app/_activity/Activity.vue"),
  [ROUTES.NOTIFICATIONS]: () =>
    import("@/app/_notifications/Notifications.vue"),
  // Wave 1: Auth flows
  [ROUTES.LOGIN]: () => import("@/app/sign-in/_login/Login.vue"),
  [ROUTES.RESET_PASSWORD]: () =>
    import("@/app/sign-in/_reset-password/ResetPassword.vue"),
  [ROUTES.REGISTER]: () => import("@/app/sign-in/_register/Register.vue"),
  [ROUTES.SETUP]: () => import("@/app/sign-in/_setup/Setup.vue"),
  // Wave 3: Gallery
  [ROUTES.PLATFORM]: () => import("@/app/games/_platform/Platform.vue"),
  [ROUTES.SEARCH]: () => import("@/app/games/_search/Search.vue"),
  [ROUTES.MUSIC]: () => import("@/app/islands/music/views/Jukebox/index.vue"),
  [ROUTES.COLLECTION]: () => import("@/app/games/_collection/Collection.vue"),
  [ROUTES.VIRTUAL_COLLECTION]: () =>
    import("@/app/games/_collection/Collection.vue"),
  [ROUTES.SMART_COLLECTION]: () =>
    import("@/app/games/_collection/Collection.vue"),
  // Wave 4: Game details
  [ROUTES.ROM]: () => import("@/app/games/_rom/details/GameDetails.vue"),
  // Wave 5: Players
  [ROUTES.EMULATORJS]: () =>
    import("@/app/games/_rom/players/_ejs/EmulatorJS.vue"),
  [ROUTES.JSDOS]: () => import("@/app/games/_rom/players/_jsdos/JsDos.vue"),
  [ROUTES.PICO8]: () => import("@/app/games/_rom/players/_pico8/Pico8.vue"),
  [ROUTES.EASYRPG]: () =>
    import("@/app/games/_rom/players/_easyrpg/EasyRpg.vue"),
  [ROUTES.PARCHMENT]: () =>
    import("@/app/games/_rom/players/_parchment/Parchment.vue"),
  [ROUTES.RUFFLE]: () => import("@/app/games/_rom/players/_ruffle/Ruffle.vue"),
  [ROUTES.STREAM]: () => import("@/app/islands/streaming/views/Stream.vue"),
  [ROUTES.STREAM_DESKTOP]: () => import("@/app/_stream/_desktop/Desktop.vue"),
  // Wave 6: Library Tools (Scan / Upload) + Pair
  [ROUTES.SCAN]: () => import("@/app/_scan/Scan.vue"),
  [ROUTES.UPLOAD]: () => import("@/app/_upload/Upload.vue"),
  [ROUTES.PAIR]: () => import("@/app/_pair/PairShell.vue"),
  // Wave 7: Settings suite
  [ROUTES.USER_PROFILE]: () => import("@/app/_user/UserProfile.vue"),
  [ROUTES.USER_INTERFACE]: () =>
    import("@/app/_user-interface/UserInterface.vue"),
  [ROUTES.LIBRARY_MANAGEMENT]: () =>
    import("@/app/_library-management/LibraryManagement.vue"),
  [ROUTES.SCAN_SETTINGS]: () => import("@/app/_scan-settings/ScanSettings.vue"),
  [ROUTES.CONVERSION_SETTINGS]: () =>
    import("@/app/islands/conversion/views/ConversionSettings.vue"),
  [ROUTES.METADATA_SOURCES]: () =>
    import("@/app/_metadata-sources/MetadataSources.vue"),
  [ROUTES.CLIENT_API_TOKENS]: () =>
    import("@/app/_client-api-tokens/ClientApiTokens.vue"),
  [ROUTES.DEVICES]: () => import("@/app/_devices/Devices.vue"),
  [ROUTES.ADMINISTRATION]: () =>
    import("@/app/_administration/Administration.vue"),
  [ROUTES.SERVER_STATS]: () => import("@/app/_server-stats/ServerStats.vue"),
  [ROUTES.LOGS]: () => import("@/app/_logs/Logs.vue"),
  [ROUTES.PLATFORMS_INDEX]: () =>
    import("@/app/games/_platforms/PlatformsIndex.vue"),
  [ROUTES.COLLECTIONS_INDEX]: () =>
    import("@/app/games/_collections/CollectionsIndex.vue"),
  // Dev tool: live gamepad input inspector.
  [ROUTES.CONTROLLER_DEBUG]: () =>
    import("@/app/_controller-debug/ControllerDebug.vue"),
};

export const routeLayouts = {
  main: () => import("@/app/shell/AppLayout.vue"),
  auth: () => import("@/app/sign-in/auth/AuthLayout.vue"),
  // Sub-layouts mounted inside AppLayout via grouping parent routes.
  // Each owns a section's chrome (sidebar / hero / etc.) and renders
  // the active child via `<router-view />`.
  settings: () => import("@/app/shell/SettingsLayout.vue"),
};
