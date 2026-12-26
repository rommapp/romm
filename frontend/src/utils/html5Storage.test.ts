import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  applyHtml5Message,
  decodeHtml5Storage,
  encodeHtml5Storage,
  html5FrameName,
  type Html5Storage,
} from "./html5Storage";

const BRIDGE = readFileSync(
  resolve(process.cwd(), "public/html5-bridge.js"),
  "utf8",
);

interface GameWindow {
  name: string;
  localStorage: Storage;
  sessionStorage: Storage;
  indexedDB?: unknown;
}

/** Runs the bridge as a game's frame would, against a player holding its saves. */
function openGame(name: string) {
  let storage: Html5Storage = {};
  const postMessage = vi.fn((message: unknown) => {
    storage = applyHtml5Message(storage, message) ?? storage;
  });
  const game = {
    name,
    parent: { postMessage },
    indexedDB: {},
  } as unknown as GameWindow;
  const page = { cookie: "" };
  class FakeNavigator {
    get serviceWorker() {
      return {};
    }
  }
  class FakeImage {
    crossOrigin: string | null = null;
    loaded: [string, string | null][] = [];
    set src(value: string) {
      this.loaded.push([value, this.crossOrigin]);
    }
  }
  // eslint-disable-next-line @typescript-eslint/no-implied-eval -- runs the shipped script
  new Function(
    "window",
    "document",
    "Navigator",
    "HTMLImageElement",
    "HTMLMediaElement",
    "MutationObserver",
    BRIDGE,
  )(
    game,
    page,
    FakeNavigator,
    FakeImage,
    class {},
    class {
      observe = vi.fn();
    },
  );
  return {
    game,
    page,
    navigator: new FakeNavigator(),
    image: new FakeImage(),
    postMessage,
    saved: () => storage,
  };
}

describe("HTML5 storage bridge", () => {
  it("starts a game on its saves", () => {
    const { game } = openGame(html5FrameName({ level: "3" }));

    expect(game.localStorage.getItem("level")).toBe("3");
    expect(game.localStorage.getItem("missing")).toBeNull();
    expect(game.localStorage.length).toBe(1);
    expect(game.localStorage.key(0)).toBe("level");
  });

  it("reports every way a game writes", () => {
    const { game, saved } = openGame(html5FrameName({}));

    game.localStorage.setItem("a", "1");
    game.localStorage.b = 2;
    expect(saved()).toEqual({ a: "1", b: "2" });
    expect(Object.keys(game.localStorage)).toEqual(["a", "b"]);
    expect("b" in game.localStorage).toBe(true);

    delete game.localStorage.a;
    expect(saved()).toEqual({ b: "2" });

    game.localStorage.clear();
    expect(saved()).toEqual({});
  });

  it("answers what every object inherits", () => {
    const { game } = openGame(html5FrameName({ level: "3" }));

    // eslint-disable-next-line no-prototype-builtins -- how games call it
    expect(game.localStorage.hasOwnProperty("level")).toBe(true);
    // eslint-disable-next-line no-prototype-builtins -- how games call it
    expect(game.localStorage.hasOwnProperty("missing")).toBe(false);
  });

  it("does not report a write that changes nothing", () => {
    const { game, postMessage } = openGame(html5FrameName({ a: "1" }));

    game.localStorage.setItem("a", "1");
    game.localStorage.removeItem("missing");

    expect(postMessage).not.toHaveBeenCalled();
  });

  it("refuses a write past the quota, as a browser does", () => {
    const { game, saved } = openGame(html5FrameName({}));

    expect(() =>
      game.localStorage.setItem("big", "x".repeat(5 * 1024 * 1024)),
    ).toThrow("Storage is full");
    expect(saved()).toEqual({});
  });

  it("saves everything a game stores up to the quota", () => {
    const { game, saved } = openGame(html5FrameName({}));
    const value = "x".repeat(5 * 1024 * 1024 - "big".length);

    game.localStorage.setItem("big", value);

    expect(saved().big).toHaveLength(value.length);
  });

  it("leaves its writes in the frame's name for the game's next page", () => {
    const first = openGame(html5FrameName({ a: "1" }));
    first.game.localStorage.setItem("b", "2");

    const second = openGame(first.game.name);

    expect(second.game.localStorage.getItem("b")).toBe("2");
  });

  it("keeps a frame inside the game, and sessionStorage, out of the saves", () => {
    const inner = openGame("");
    inner.game.localStorage.setItem("a", "1");
    const outer = openGame(html5FrameName({}));
    outer.game.sessionStorage.setItem("a", "1");

    expect(inner.game.localStorage.getItem("a")).toBe("1");
    expect(inner.postMessage).not.toHaveBeenCalled();
    expect(outer.postMessage).not.toHaveBeenCalled();
  });

  it("loads images with CORS, so a canvas can read them", () => {
    const { image } = openGame(html5FrameName({}));

    image.src = "sprite.png";

    expect(image.loaded).toEqual([["sprite.png", "anonymous"]]);
  });

  it("replaces the other APIs that throw in the sandbox", () => {
    const { game, page, navigator } = openGame(html5FrameName({}));

    page.cookie = "seen=1; path=/";
    page.cookie = "lang=en";

    expect(page.cookie).toBe("seen=1; lang=en");

    page.cookie = "seen=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    page.cookie = "lang=; Max-Age=0";
    page.cookie = "level=2; expires=Fri, 31 Dec 9999 23:59:59 GMT";
    expect(page.cookie).toBe("level=2");
    expect(game.indexedDB).toBeUndefined();
    expect("serviceWorker" in navigator).toBe(false);
  });
});

describe("applyHtml5Message", () => {
  it.each([
    ["another message", { type: "resize" }],
    ["no object", "romm:html5-storage"],
    ["a key that is no string", { type: "romm:html5-storage", key: 1 }],
    [
      "a value that is no string",
      { type: "romm:html5-storage", key: "a", value: {} },
    ],
    [
      "a write past the limit",
      {
        type: "romm:html5-storage",
        key: "a",
        value: "x".repeat(5 * 1024 * 1024),
      },
    ],
  ])("ignores %s", (_label, message) => {
    expect(applyHtml5Message({ a: "1" }, message)).toBeNull();
  });
});

describe("storage saves", () => {
  it("survive a round trip", () => {
    const storage = { name: "Zoë", data: '{"hp":3}' };
    expect(decodeHtml5Storage(encodeHtml5Storage(storage))).toEqual(storage);
  });

  it.each(["not json", "[1]", "null"])("read %s as empty", (text) => {
    expect(decodeHtml5Storage(new TextEncoder().encode(text))).toEqual({});
  });
});
