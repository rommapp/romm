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
  import("@/app/views/NotFound.vue");

export const routeComponents: Partial<Record<RouteName, RouteViewLoader>> = {
  [ROUTES.HOME]: () => import("@/app/views/Home.vue"),
  [ROUTES.ACTIVITY]: () => import("@/app/views/Activity.vue"),
  [ROUTES.NOTIFICATIONS]: () => import("@/app/views/Notifications.vue"),
  // Wave 1: Auth flows
  [ROUTES.LOGIN]: () => import("@/app/views/Auth/Login.vue"),
  [ROUTES.RESET_PASSWORD]: () => import("@/app/views/Auth/ResetPassword.vue"),
  [ROUTES.REGISTER]: () => import("@/app/views/Auth/Register.vue"),
  [ROUTES.SETUP]: () => import("@/app/views/Auth/Setup.vue"),
  // Wave 3: Gallery
  [ROUTES.PLATFORM]: () => import("@/app/views/Gallery/Platform.vue"),
  [ROUTES.SEARCH]: () => import("@/app/views/Gallery/Search.vue"),
  [ROUTES.MUSIC]: () => import("@/app/islands/music/views/Jukebox/index.vue"),
  [ROUTES.COLLECTION]: () => import("@/app/views/Gallery/Collection.vue"),
  [ROUTES.VIRTUAL_COLLECTION]: () =>
    import("@/app/views/Gallery/Collection.vue"),
  [ROUTES.SMART_COLLECTION]: () => import("@/app/views/Gallery/Collection.vue"),
  // Wave 4: Game details
  [ROUTES.ROM]: () => import("@/app/views/GameDetails.vue"),
  // Wave 5: Players
  [ROUTES.EMULATORJS]: () => import("@/app/views/Player/EmulatorJS.vue"),
  [ROUTES.JSDOS]: () => import("@/app/views/Player/JsDos.vue"),
  [ROUTES.PICO8]: () => import("@/app/views/Player/Pico8.vue"),
  [ROUTES.EASYRPG]: () => import("@/app/views/Player/EasyRpg.vue"),
  [ROUTES.PARCHMENT]: () => import("@/app/views/Player/Parchment.vue"),
  [ROUTES.RUFFLE]: () => import("@/app/views/Player/Ruffle.vue"),
  [ROUTES.STREAM]: () => import("@/app/islands/streaming/views/Stream.vue"),
  [ROUTES.STREAM_DESKTOP]: () => import("@/app/views/Player/Desktop.vue"),
  // Wave 6: Library Tools (Scan / Upload) + Pair
  [ROUTES.SCAN]: () => import("@/app/views/Scan.vue"),
  [ROUTES.UPLOAD]: () => import("@/app/views/Upload.vue"),
  [ROUTES.PAIR]: () => import("@/app/views/PairShell.vue"),
  // Wave 7: Settings suite
  [ROUTES.USER_PROFILE]: () => import("@/app/views/Settings/UserProfile.vue"),
  [ROUTES.USER_INTERFACE]: () =>
    import("@/app/views/Settings/UserInterface.vue"),
  [ROUTES.LIBRARY_MANAGEMENT]: () =>
    import("@/app/views/Settings/LibraryManagement.vue"),
  [ROUTES.SCAN_SETTINGS]: () => import("@/app/views/Settings/ScanSettings.vue"),
  [ROUTES.CONVERSION_SETTINGS]: () =>
    import("@/app/islands/conversion/views/ConversionSettings.vue"),
  [ROUTES.METADATA_SOURCES]: () =>
    import("@/app/views/Settings/MetadataSources.vue"),
  [ROUTES.CLIENT_API_TOKENS]: () =>
    import("@/app/views/Settings/ClientApiTokens.vue"),
  [ROUTES.DEVICES]: () => import("@/app/views/Settings/Devices.vue"),
  [ROUTES.ADMINISTRATION]: () =>
    import("@/app/views/Settings/Administration.vue"),
  [ROUTES.SERVER_STATS]: () => import("@/app/views/Settings/ServerStats.vue"),
  [ROUTES.LOGS]: () => import("@/app/views/Settings/Logs.vue"),
  [ROUTES.PLATFORMS_INDEX]: () => import("@/app/views/PlatformsIndex.vue"),
  [ROUTES.COLLECTIONS_INDEX]: () => import("@/app/views/CollectionsIndex.vue"),
  // Dev tool: live gamepad input inspector.
  [ROUTES.CONTROLLER_DEBUG]: () => import("@/app/views/ControllerDebug.vue"),
};

export const routeLayouts = {
  main: () => import("@/app/layouts/AppLayout.vue"),
  auth: () => import("@/app/layouts/AuthLayout.vue"),
  // Sub-layouts mounted inside AppLayout via grouping parent routes.
  // Each owns a section's chrome (sidebar / hero / etc.) and renders
  // the active child via `<router-view />`.
  settings: () => import("@/app/layouts/SettingsLayout.vue"),
};
