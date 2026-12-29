import { describe, expect, it } from "vitest";
import router, { ROUTES } from "@/app/plugins/router";
import { notFoundComponent, pageAt } from "./routes";

function leafRouteFor(path: string) {
  const matched = router.resolve(path).matched;
  return matched[matched.length - 1]!;
}

const pageFolders = Object.keys(import.meta.glob("../**/*.page.vue")).map(
  (file) => file.slice("..".length, file.lastIndexOf("/")),
);

describe("v2 route resolution", () => {
  it("renders the 404 view for an unmatched URL", () => {
    const leaf = leafRouteFor("/settings/administration");

    expect(leaf.name).toBe(ROUTES.NOT_FOUND);
    expect(leaf.components?.default).toBe(notFoundComponent);
  });

  it.each([
    ["/", ROUTES.HOME, "/home"],
    ["/administration", ROUTES.ADMINISTRATION, "/administration"],
    ["/pair?code=ABC123", ROUTES.PAIR, "/pair"],
    ["/pair/device", ROUTES.PAIR_DEVICE, "/pair/device"],
    ["/rom/3", ROUTES.ROM, "/rom/:rom"],
    ["/rom/3/ejs", ROUTES.EMULATORJS, "/rom/:rom/ejs"],
    ["/collection/smart/3", ROUTES.SMART_COLLECTION, "/collection"],
  ])("renders the page for %s", (url, name, page) => {
    const leaf = leafRouteFor(url);

    expect(leaf.name).toBe(name);
    expect(leaf.components?.default).toBe(pageAt(page));
  });

  it.each(pageFolders)("has a route for the page in app%s", (folder) => {
    const page = pageAt(folder.replaceAll("/_", "/"));
    const used = router.getRoutes().map((route) => route.components?.default);

    expect(used).toContain(page);
  });
});

describe("pageAt", () => {
  it("refuses a URL without a page in its folder", () => {
    expect(() => pageAt("/rom/:rom/nope")).toThrow("app/_rom/_nope/");
  });
});
