import { describe, expect, it } from "vitest";
import {
  aboveTheirUsers,
  outsideTheSides,
  outsideTheirRoute,
  readCode,
  sharedButPrivate,
  type Code,
} from "../scripts/checkFolders";

const HOME = "app/_home/Home.page.vue";
const SCAN = "app/_scan/Scan.page.vue";
const EJS = "app/_rom/_ejs/EmulatorJS.page.vue";
const JSDOS = "app/_rom/_jsdos/JsDos.page.vue";

const pages = [HOME, SCAN, EJS, JSDOS];

function codeWith(links: [from: string, to: string][], extra = {}): Code {
  const named = links.flat();
  return {
    files: [...new Set([...pages, ...named])].sort(),
    links: links.map(([from, to]) => ({ from, to })),
    opens: [],
    pages,
    layouts: [],
    ...extra,
  };
}

const moves = (found: { file: string; to: string }[]) =>
  found.map(({ file, to }) => [file, to]);

describe("outsideTheSides", () => {
  it("moves code that sits next to app and lib into app", () => {
    const code = codeWith([[HOME, "components/Gallery/NewFilter.vue"]]);
    expect(moves(outsideTheSides(code))).toEqual([
      [
        "components/Gallery/NewFilter.vue",
        "app/components/Gallery/NewFilter.vue",
      ],
    ]);
  });

  it("accepts the four folders of src and main.ts", () => {
    const code = codeWith([
      ["main.ts", "locales/index.ts"],
      [HOME, "lib/utils/tween.ts"],
      [HOME, "__generated__/index.ts"],
    ]);
    expect(outsideTheSides(code)).toEqual([]);
  });
});

describe("outsideTheirRoute", () => {
  it("moves a file that only one route can reach", () => {
    const code = codeWith([
      [HOME, "app/components/Home/Hero.vue"],
      ["app/components/Home/Hero.vue", "app/utils/hero.ts"],
    ]);
    expect(moves(outsideTheirRoute(code))).toEqual([
      ["app/components/Home/Hero.vue", "app/_home/Hero.vue"],
      ["app/utils/hero.ts", "app/_home/hero.ts"],
    ]);
  });

  it("moves a file that sibling routes share into the folder above them", () => {
    const code = codeWith([
      [EJS, "app/utils/exit.ts"],
      [JSDOS, "app/utils/exit.ts"],
    ]);
    expect(moves(outsideTheirRoute(code))).toEqual([
      ["app/utils/exit.ts", "app/_rom/exit.ts"],
    ]);
  });

  it("leaves a file that unrelated routes share", () => {
    const code = codeWith([
      [HOME, "app/utils/time.ts"],
      [SCAN, "app/utils/time.ts"],
    ]);
    expect(outsideTheirRoute(code)).toEqual([]);
  });

  it("counts a dialog as used by whoever opens it, not by its loader", () => {
    const dialog = "app/components/Dialogs/Delete.vue";
    const code = codeWith(
      [["app/components/Dialogs/GlobalDialogs.vue", dialog]],
      { opens: [{ from: SCAN, to: dialog }] },
    );
    expect(moves(outsideTheirRoute(code))).toEqual([
      [dialog, "app/_scan/Delete.vue"],
    ]);
  });

  it("counts a declaration file as a user", () => {
    const code = codeWith([
      [SCAN, "app/utils/scan.ts"],
      [HOME, "app/types/emitter.d.ts"],
      ["app/types/emitter.d.ts", "app/utils/scan.ts"],
    ]);
    expect(outsideTheirRoute(code)).toEqual([]);
  });

  it.each([
    ["an island", "app/islands/snapshots/store.ts", [HOME]],
    ["an always-mounted component", "app/components/Banner.vue", []],
  ])("leaves a file that a route shares with %s", (_, other, openers) => {
    const code = codeWith([
      ["app/layouts/GlobalDialogs.vue", "app/components/Banner.vue"],
      ...openers.map((from): [string, string] => [from, other]),
      [other, "app/utils/version.ts"],
      [HOME, "app/utils/version.ts"],
    ]);
    expect(outsideTheirRoute(code)).toEqual([]);
  });

  it("leaves files in lib and in islands", () => {
    const code = codeWith([
      [HOME, "lib/utils/time.ts"],
      [HOME, "app/islands/music/store.ts"],
    ]);
    expect(outsideTheirRoute(code)).toEqual([]);
  });
});

describe("aboveTheirUsers", () => {
  const card = "app/components/GameCard/GameCard.vue";

  it("moves a shared file into the one feature that uses it", () => {
    const code = codeWith([[card, "app/composables/useCover.ts"]]);
    expect(moves(aboveTheirUsers(code))).toEqual([
      ["app/composables/useCover.ts", "app/components/GameCard/useCover.ts"],
    ]);
  });

  it("leaves a file that two features use", () => {
    const code = codeWith([
      [card, "app/composables/useCover.ts"],
      ["app/components/Gallery/Grid.vue", "app/composables/useCover.ts"],
    ]);
    expect(aboveTheirUsers(code)).toEqual([]);
  });

  it("never treats a drawer as a feature", () => {
    const code = codeWith([["app/stores/roms.ts", "app/utils/rom.ts"]]);
    expect(aboveTheirUsers(code)).toEqual([]);
  });
});

describe("sharedButPrivate", () => {
  const usedByTwo = (file: string, other = SCAN) =>
    moves(
      sharedButPrivate(
        codeWith([
          [file.startsWith("app/_home/") ? HOME : EJS, file],
          [other, file],
        ]),
      ),
    );

  it.each([
    ["app/_home/helper.ts", "app/utils/helper.ts"],
    ["app/_home/Badge.vue", "app/components/shared/Badge.vue"],
    ["app/_home/useClock/index.ts", "app/composables/useClock/index.ts"],
    ["app/_home/api/clock.ts", "app/services/api/clock.ts"],
  ])("moves %s out when an unrelated page uses it", (file, to) => {
    expect(usedByTwo(file)).toEqual([[file, to]]);
  });

  it("moves a file up to the route folder its users share", () => {
    expect(usedByTwo("app/_rom/_ejs/intent.ts", JSDOS)).toEqual([
      ["app/_rom/_ejs/intent.ts", "app/_rom/intent.ts"],
    ]);
  });

  it("accepts a file used only inside its route folder", () => {
    const code = codeWith([
      [EJS, "app/_rom/helper.ts"],
      [JSDOS, "app/_rom/helper.ts"],
    ]);
    expect(sharedButPrivate(code)).toEqual([]);
  });
});

describe("readCode", () => {
  it("reads the pages and the layouts that hold them", () => {
    const { pages: found, layouts } = readCode();
    expect(found).toEqual(expect.arrayContaining([HOME, EJS]));
    expect(layouts).toEqual([
      "app/layouts/AppLayout.vue",
      "app/layouts/AuthLayout.vue",
      "app/layouts/SettingsLayout.vue",
    ]);
  }, 30_000);
});
