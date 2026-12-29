import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { RouteLocationNormalized } from "vue-router";
import router, { applyRouteTitle, ROUTES } from "@/app/plugins/router";
import storeAuth from "@/app/stores/auth";
import storeRoms from "@/app/stores/roms";
import { stubStartViewTransition } from "@/app/test-utils/viewTransition";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import { userFixture } from "@/app/utils/user.fixtures";
import i18n, { localesReady } from "@/locales";

const { getRom, stubView } = vi.hoisted(() => ({
  getRom: vi.fn(),
  stubView: () => ({ default: { render: () => null } }),
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom },
}));

// Navigating resolves the route's lazy views, which import most of the app and
// outlast the test timeout when the whole suite transforms in parallel.
vi.mock("@/app/layouts/AppLayout.vue", stubView);
vi.mock("@/app/_rom/GameDetails.page.vue", stubView);
vi.mock("@/app/_home/Home.page.vue", stubView);
vi.mock("@/app/_platforms/PlatformsIndex.page.vue", stubView);
vi.mock("@/app/_scan/Scan.page.vue", stubView);
vi.mock("@/app/_not-found/NotFound.page.vue", stubView);

describe("route titles", () => {
  beforeAll(async () => {
    await localesReady;
  });

  it("stores i18n keys that resolve against the locale messages", () => {
    const titles = router
      .getRoutes()
      .map((route) => route.meta.title)
      .filter((title): title is string => typeof title === "string");

    expect(titles.length).toBeGreaterThan(0);

    for (const title of titles) {
      // Route definitions must hold the key, not an eagerly translated
      // string: messages load after the route table is built.
      expect(title).toMatch(/^[a-z0-9-]+\.[a-z0-9-]+$/);
      expect(i18n.global.t(title)).not.toBe(title);
    }
  });
});

describe("applyRouteTitle", () => {
  const routeAt = (
    path: string,
    meta: RouteLocationNormalized["meta"] = {},
  ): RouteLocationNormalized => {
    const resolved = router.resolve(path);
    return { ...resolved, name: resolved.name ?? undefined, meta };
  };

  beforeAll(async () => {
    await localesReady;
  });

  beforeEach(() => {
    document.title = "";
  });

  it("translates the route's i18n key", () => {
    applyRouteTitle(routeAt("/", { title: "settings.home" }));
    expect(document.title).toBe(i18n.global.t("settings.home"));
  });

  it("falls back to RomM on a route that owns no title", () => {
    applyRouteTitle(routeAt("/rom/1"), routeAt("/"));
    expect(document.title).toBe("RomM");
  });

  it("keeps the view's title across a query-only navigation", () => {
    document.title = "Chrono Trigger";
    applyRouteTitle(routeAt("/rom/1"), routeAt("/rom/1"));
    expect(document.title).toBe("Chrono Trigger");
  });

  it("still applies a route title on a query-only navigation", () => {
    document.title = "stale";
    applyRouteTitle(routeAt("/", { title: "settings.home" }), routeAt("/"));
    expect(document.title).toBe(i18n.global.t("settings.home"));
  });
});

it("only animates navigation after the initial route", async () => {
  await localesReady;
  storeAuth().setCurrentUser(userFixture({ id: 1 }));
  await stubStartViewTransition(Promise.resolve());

  try {
    await router.push({ name: ROUTES.PLATFORMS_INDEX });
    expect(router.currentRoute.value.name).toBe(ROUTES.PLATFORMS_INDEX);
    expect(document.startViewTransition).not.toHaveBeenCalled();

    await router.push({ name: ROUTES.HOME });
    expect(document.startViewTransition).toHaveBeenCalledOnce();
  } finally {
    Reflect.deleteProperty(document, "startViewTransition");
  }
});

describe("the rom route", () => {
  beforeAll(async () => {
    await localesReady;
  });

  // A play page writes saves server-side and then navigates here, so an id
  // matching the route is not proof the store's copy is current.
  it("re-reads a rom the store already holds", async () => {
    const roms = storeRoms();
    storeAuth().setCurrentUser(userFixture({ id: 1 }));
    roms.setCurrentRom(
      detailedRomFixture({ id: 9, name: "before the session" }),
    );
    getRom.mockResolvedValue({
      data: detailedRomFixture({ id: 9, name: "after the session" }),
    });

    await router.push({ name: ROUTES.ROM, params: { rom: 9 } });

    expect(getRom).toHaveBeenCalledWith({ romId: 9 });
    expect(roms.currentRom?.name).toBe("after the session");
    expect(roms.getDetailedRom(9)?.name).toBe("after the session");
  });
});

describe("the scan route", () => {
  beforeAll(async () => {
    await localesReady;
  });

  beforeEach(async () => {
    storeAuth().setCurrentUser(userFixture({ id: 1 }));
    await router.push({ name: ROUTES.HOME });
  });

  it.each([
    [["tasks.run"], ROUTES.SCAN],
    [["platforms.write"], ROUTES.SCAN],
    [["platforms.read"], ROUTES.NOT_FOUND],
  ])("takes a user holding %j to %s", async (scopes, destination) => {
    storeAuth().setCurrentUser(userFixture({ id: 1, oauth_scopes: scopes }));

    await router.push({ name: ROUTES.SCAN });

    expect(router.currentRoute.value.name).toBe(destination);
  });
});
