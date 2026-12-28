import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { changePlayerDocument, PLAYER_PATH } from "./playerDocument";

const pushState = vi.fn();
const reload = vi.fn();
const replace = vi.fn();

function loadedAt(path: string) {
  vi.spyOn(performance, "getEntriesByType").mockReturnValue([
    { name: `http://localhost${path}` } as PerformanceEntry,
  ]);
}

beforeEach(() => {
  vi.stubGlobal("location", { pathname: "/rom/1", reload, replace });
  vi.stubGlobal("history", { pushState });
  pushState.mockReset();
  reload.mockReset();
  replace.mockReset();
});

describe("changePlayerDocument", () => {
  it.each(["/rom/1/jsdos", "/rom/1/ruffle", "/rom/1/Ruffle/"])(
    "loads %s as a new document",
    (path) => {
      loadedAt("/rom/1");

      expect(changePlayerDocument(path, `${path}?from=home`)).toBe(true);
      expect(pushState).toHaveBeenCalledWith(null, "", `${path}?from=home`);
      expect(reload).toHaveBeenCalledOnce();
    },
  );

  it("adds no history entry when Back or Forward leads to the player", () => {
    loadedAt("/rom/1");
    window.location.pathname = "/rom/1/ruffle";

    expect(changePlayerDocument("/rom/1/ruffle", "/rom/1/ruffle")).toBe(true);
    expect(pushState).not.toHaveBeenCalled();
    expect(reload).toHaveBeenCalledOnce();
  });

  it("replaces the player's document on the way out", () => {
    loadedAt("/rom/1/ruffle?from=home");

    expect(changePlayerDocument("/platform/2", "/platform/2")).toBe(true);
    expect(replace).toHaveBeenCalledWith("/platform/2");
  });

  it("loads another document between the two players", () => {
    loadedAt("/rom/1/jsdos");

    expect(changePlayerDocument("/rom/2/ruffle", "/rom/2/ruffle")).toBe(true);
  });

  it.each([
    ["/rom/1/ruffle", "/rom/1/ruffle"],
    ["/", "/rom/1"],
    ["/rom/1", "/rom/1/ejs"],
  ])("keeps the document from %s to %s", (from, to) => {
    loadedAt(from);

    expect(changePlayerDocument(to, to)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(replace).not.toHaveBeenCalled();
  });
});

// The dev container mounts frontend/ alone, so the template is out of reach there.
const TEMPLATE = resolve(
  process.cwd(),
  "../docker/nginx/templates/default.conf.template",
);

describe.skipIf(!existsSync(TEMPLATE) && !process.env.CI)("nginx", () => {
  it("sends the policy for the same paths", () => {
    const location = /location ~\* (\^\/rom\/\S+) \{/.exec(
      readFileSync(TEMPLATE, "utf8"),
    );

    expect(new RegExp(location![1]!, "i").source).toBe(PLAYER_PATH.source);
  });
});
