import { storeToRefs } from "pinia";
import { watch } from "vue";
import {
  createRouter,
  createWebHistory,
  START_LOCATION,
  type NavigationGuardWithThis,
  type RouteLocationNormalized,
} from "vue-router";
import { DEFAULT_TITLE } from "@/app/composables/usePageTitle";
import {
  isAuthExemptRoute,
  ROUTE_SCOPES,
  ROUTES,
  type RouteName,
} from "@/app/plugins/routeNames";
import {
  dropSupersededSkip,
  isTransitionSkipped,
  startViewTransition,
} from "@/app/plugins/transition";
import {
  notFoundComponent,
  page,
  pageAt,
  routeLayouts,
} from "@/app/router/routes";
import romApi from "@/app/services/api/rom";
import storeAuth from "@/app/stores/auth";
import storeHeartbeat from "@/app/stores/heartbeat";
import storeRoms from "@/app/stores/roms";
import type { User } from "@/app/stores/users";
import { changePlayerDocument } from "@/app/utils/playerDocument";
import i18n, { loadLocale } from "@/locales";

export { isAuthExemptRoute, ROUTES };

const routes = [
  {
    path: "/setup",
    component: routeLayouts.auth,
    children: [
      {
        path: "",
        name: ROUTES.SETUP,
        meta: {
          title: "login.setup-wizard",
        },
        component: pageAt("/setup"),
      },
    ],
  },
  {
    path: "/login",
    component: routeLayouts.auth,
    children: [
      {
        path: "",
        name: ROUTES.LOGIN,
        meta: {
          title: "login.login",
        },
        component: pageAt("/login"),
      },
    ],
  },
  {
    path: "/reset-password",
    component: routeLayouts.auth,
    children: [
      {
        path: "",
        name: ROUTES.RESET_PASSWORD,
        meta: {
          title: "login.reset-password",
        },
        component: pageAt("/reset-password"),
      },
    ],
  },
  {
    path: "/register",
    component: routeLayouts.auth,
    children: [
      {
        path: "",
        name: ROUTES.REGISTER,
        meta: {
          title: "login.register",
        },
        component: pageAt("/register"),
      },
    ],
  },
  {
    path: "/",
    name: ROUTES.MAIN,
    component: routeLayouts.main,
    children: [
      {
        path: "",
        name: ROUTES.HOME,
        meta: {
          title: "settings.home",
        },
        component: pageAt("home"),
      },
      {
        ...page("search"),
        name: ROUTES.SEARCH,
        meta: {
          title: "common.search",
        },
      },
      {
        path: "music/:mode?",
        name: ROUTES.MUSIC,
        meta: { title: "common.jukebox" },
        component: () => import("@/app/islands/music/views/Jukebox/index.vue"),
      },
      {
        ...page("platform/:platform"),
        name: ROUTES.PLATFORM,
      },
      {
        ...page("collection/:collection"),
        name: ROUTES.COLLECTION,
      },
      {
        path: "collection/virtual/:collection",
        name: ROUTES.VIRTUAL_COLLECTION,
        component: pageAt("collection"),
      },
      {
        path: "collection/smart/:collection",
        name: ROUTES.SMART_COLLECTION,
        component: pageAt("collection"),
      },
      {
        ...page("rom/:rom"),
        name: ROUTES.ROM,
        beforeEnter: (async (to, _from, next) => {
          const romsStore = storeRoms();

          // Read the ROM on every entry, a matching id included: a play page
          // writes saves server-side, then navigates here to hand the tab back.
          try {
            const data = await romApi.getRom({
              romId: parseInt(to.params.rom as string),
            });
            romsStore.setCurrentRom(data.data);
          } catch (error) {
            console.error(error);
          }
          next();
        }) as NavigationGuardWithThis<undefined>,
      },
      {
        ...page("rom/:rom/ejs"),
        name: ROUTES.EMULATORJS,
      },
      {
        ...page("rom/:rom/jsdos"),
        name: ROUTES.JSDOS,
      },
      {
        ...page("rom/:rom/pico8"),
        name: ROUTES.PICO8,
      },
      {
        ...page("rom/:rom/easyrpg"),
        name: ROUTES.EASYRPG,
      },
      {
        ...page("rom/:rom/parchment"),
        name: ROUTES.PARCHMENT,
      },
      {
        ...page("rom/:rom/ruffle"),
        name: ROUTES.RUFFLE,
      },
      {
        path: "rom/:rom/stream",
        name: ROUTES.STREAM,
        component: () => import("@/app/islands/streaming/views/Stream.vue"),
      },
      {
        // No :rom, unlike the player route: a desktop session runs no game.
        // The container is a query param because its key is a URL.
        ...page("stream/desktop"),
        name: ROUTES.STREAM_DESKTOP,
      },
      // Settings group: every settings route shares the same sub-layout
      // (sidebar + content panel). Library Tools (Scan / Upload / Patcher)
      // live here too so they share the settings sidebar shell.
      {
        path: "",
        component: routeLayouts.settings,
        children: [
          {
            ...page("scan"),
            name: ROUTES.SCAN,
            meta: {
              title: "scan.scan",
              bare: true,
            },
          },
          {
            ...page("upload"),
            name: ROUTES.UPLOAD,
            meta: {
              title: "common.upload-roms",
              fill: "desktop",
            },
          },
          {
            ...page("activity"),
            name: ROUTES.ACTIVITY,
            meta: {
              title: "activity.active-sessions",
              bare: true,
            },
          },
          {
            ...page("notifications"),
            name: ROUTES.NOTIFICATIONS,
            meta: {
              title: "notifications.notifications",
              bare: true,
            },
          },
          {
            ...page("user/:user"),
            name: ROUTES.USER_PROFILE,
            meta: { bare: true },
          },
          {
            ...page("user-interface"),
            name: ROUTES.USER_INTERFACE,
            meta: {
              title: "common.user-interface",
              bare: true,
            },
          },
          {
            ...page("library-management"),
            name: ROUTES.LIBRARY_MANAGEMENT,
            meta: {
              title: "common.library-management",
              bare: true,
            },
          },
          {
            ...page("scan-settings"),
            name: ROUTES.SCAN_SETTINGS,
            meta: {
              title: "settings.scan-settings",
              bare: true,
            },
          },
          {
            path: "conversion-settings",
            name: ROUTES.CONVERSION_SETTINGS,
            meta: {
              title: "settings.conversion-settings",
              bare: true,
            },
            component: () =>
              import("@/app/islands/conversion/views/ConversionSettings.vue"),
          },
          {
            ...page("metadata-sources"),
            name: ROUTES.METADATA_SOURCES,
            meta: {
              title: "scan.metadata-sources",
              bare: true,
            },
          },
          {
            ...page("client-api-tokens"),
            name: ROUTES.CLIENT_API_TOKENS,
            meta: {
              title: "settings.client-api-tokens",
              bare: true,
            },
          },
          {
            ...page("devices"),
            name: ROUTES.DEVICES,
            meta: {
              title: "settings.devices",
              bare: true,
            },
          },
          {
            ...page("administration"),
            name: ROUTES.ADMINISTRATION,
            meta: {
              title: "common.administration",
              bare: true,
            },
          },
          {
            ...page("server-stats"),
            name: ROUTES.SERVER_STATS,
            meta: {
              title: "common.server-stats",
              bare: true,
            },
          },
          {
            ...page("logs"),
            name: ROUTES.LOGS,
            meta: {
              title: "common.logs",
              bare: true,
              // The log panel fills the viewport and scrolls internally
              // instead of growing the document: see SettingsLayout `fill`.
              fill: true,
            },
          },
          {
            // Controller-debug lives outside the Settings sidebar
            // but reuses the same chrome (sidebar layout + bare
            // body) so the input system inspector reads as another
            // settings-adjacent tool rather than a standalone view.
            ...page("controller-debug"),
            name: ROUTES.CONTROLLER_DEBUG,
            meta: { title: "settings.controller-debug", bare: true },
          },
        ],
      },
      {
        ...page("platforms"),
        name: ROUTES.PLATFORMS_INDEX,
        meta: { title: "common.platforms" },
      },
      {
        ...page("collections"),
        name: ROUTES.COLLECTIONS_INDEX,
        meta: { title: "common.collections" },
      },
      {
        path: ":pathMatch(.*)*",
        name: ROUTES.NOT_FOUND,
        component: notFoundComponent,
      },
    ],
  },
  {
    ...page("/pair/device"),
    name: ROUTES.PAIR_DEVICE,
  },
  {
    ...page("/pair"),
    name: ROUTES.PAIR,
  },
];

const router = createRouter({
  history: createWebHistory(process.env.BASE_URL),
  routes,
  scrollBehavior(to, from, savedPosition) {
    // popstate (back/forward): restore the saved offset.
    if (savedPosition) return savedPosition;
    // Same path → only query/hash changed (e.g., the v2 GameDetails
    // tab/subtab params, gallery filter syncs). The user's view should
    // stay where it is; scrolling to top would make the URL update
    // visible as a UX jump.
    if (to.path === from.path) return false;
    // Genuine route change: start fresh from the top.
    return { left: 0, top: 0 };
  },
});

function checkRoutePermissions(route: string, user: User | null): boolean {
  // No checks needed for login and setup pages
  if (isAuthExemptRoute(route)) {
    return true;
  }

  // No user, no access
  if (!user) return false;

  const scopes = ROUTE_SCOPES[route as RouteName];
  return !scopes || scopes.some((scope) => user.oauth_scopes.includes(scope));
}

// `meta.title` holds an i18n key, translated per navigation rather than when
// the route table is built. Messages load asynchronously and aren't there yet
// at module-eval time.
export function applyRouteTitle(
  route: RouteLocationNormalized,
  from?: RouteLocationNormalized,
) {
  if (route.meta.title) {
    document.title = i18n.global.t(route.meta.title as string);
    return;
  }
  // A query/hash-only navigation leaves the view mounted, so `usePageTitle`
  // won't refire and the fallback would drop the title it already set.
  if (from && route.path === from.path) return;
  document.title = DEFAULT_TITLE;
}

router.beforeEach((to, from, next) => {
  const heartbeat = storeHeartbeat();
  const auth = storeAuth();
  const { user } = storeToRefs(auth);
  const currentRoute = to.name?.toString();

  try {
    // Backend unreachable/broken: we can't trust the setup/auth state, and
    // bouncing to /login would just strand the user on a page that can't work
    // either. Let them stay on (and navigate within) whatever the cached state
    // allows; the offline notice explains it and the connection layer
    // re-routes correctly once the backend answers again.
    if (!heartbeat.connected) {
      applyRouteTitle(to, from);
      return next();
    }

    // Handle setup wizard
    if (heartbeat.value.SYSTEM.SHOW_SETUP_WIZARD) {
      return currentRoute !== "setup" ? next({ name: ROUTES.SETUP }) : next();
    }

    // Handle authentication: unauth'd users visiting a non-exempt route
    // land on /login. Without this branch, they fall through to the
    // permission check below, fail it, get redirected to the catch-all 404
    // (which matches /), and the guard re-runs forever.
    if (!user.value && (!currentRoute || !isAuthExemptRoute(currentRoute))) {
      return next({
        name: ROUTES.LOGIN,
        query: {
          next: to.query.next ?? to.fullPath,
        },
      });
    }

    // SHOW_SETUP_WIZARD is false here, so setup is already done: nobody
    // belongs on /setup anymore. `/setup` is auth-exempt (so the block above
    // won't bounce an unauthenticated visitor), so redirect both cases:
    // authenticated users go home, everyone else to login. Without covering
    // the unauth case, a stale link / manual nav to /setup would strand the
    // user on the wizard, whose API then 403s once an admin exists.
    if (currentRoute === ROUTES.SETUP) {
      return next({ name: user.value ? ROUTES.HOME : ROUTES.LOGIN });
    }

    // Check permissions
    if (currentRoute && !checkRoutePermissions(currentRoute, user.value)) {
      return next({ name: ROUTES.NOT_FOUND });
    }

    // DISABLE_LOGS_VIEWER takes the log tab away; an admin still has the
    // event log there, anyone else has nothing left on the page.
    if (
      currentRoute === ROUTES.LOGS &&
      heartbeat.value.FRONTEND.DISABLE_LOGS_VIEWER &&
      user.value?.role !== "admin"
    ) {
      return next({ name: ROUTES.NOT_FOUND });
    }

    applyRouteTitle(to, from);
    next();
  } catch (error) {
    console.error("Navigation guard error:", error);
    document.title = DEFAULT_TITLE;
    next({ name: ROUTES.LOGIN });
  }
});

// After the guard above, so its redirects are settled first. Aborting would have the
// router undo a Back, which cancels the page load, so the navigation stays pending.
router.beforeEach((to) =>
  changePlayerDocument(to.path, to.fullPath)
    ? new Promise<boolean>(() => {})
    : true,
);

// The stored language is applied when the app mounts, after the first
// navigation has already resolved the title in the default locale. Routes
// whose view owns its title (usePageTitle) carry no `meta.title` and keep it.
watch(i18n.global.locale, async (locale) => {
  await loadLocale(locale);
  const route = router.currentRoute.value;
  if (route.meta.title) applyRouteTitle(route);
});

router.beforeResolve(async (to, from) => {
  // The initial route has no previous view to animate.
  if (from === START_LOCATION) return;
  // Query/hash-only changes (same path: e.g. the v2 GameDetails `?tab=`
  // param) aren't a real view change. Running a view transition would
  // snapshot every `view-transition-name` element (like the details cover)
  // into the browser's top layer for the crossfade, briefly floating it over
  // the fixed navbar. Skip them: matching `scrollBehavior` above.
  if (to.path === from.path || isTransitionSkipped(to)) return;
  const viewTransition = startViewTransition();
  await viewTransition.captured;
});

// The mark outlives its navigation: it only matches the page already shown,
// and the next navigation anywhere else drops it before any guard reads it.
router.beforeEach((to) => dropSupersededSkip(to));

export default router;
