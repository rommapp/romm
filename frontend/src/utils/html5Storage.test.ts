import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  decodeHtml5Storage,
  encodeHtml5Storage,
  startHtml5Storage,
  type Html5StorageSession,
} from "./html5Storage";

const THEME_KEY = "user:7:settings.theme";
let session: Html5StorageSession | null = null;

function start(saved = {}) {
  session = startHtml5Storage(saved);
  return session;
}

function clearedByGame() {
  localStorage.clear();
  window.dispatchEvent(
    new StorageEvent("storage", { key: null, storageArea: localStorage }),
  );
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem(THEME_KEY, "dark");
});

afterEach(() => {
  session?.end();
  session = null;
});

describe("startHtml5Storage", () => {
  it("hands the game its save and reads back only the game's entries", () => {
    const { read } = start({ level: "3" });
    expect(localStorage.getItem("level")).toBe("3");

    localStorage.setItem("level", "4");
    localStorage.setItem("coins", "9");

    expect(read()).toEqual({ level: "4", coins: "9" });
  });

  it("leaves only RomM's entries behind when it ends", () => {
    const { end } = start({ level: "3" });
    localStorage.setItem("coins", "9");

    end();

    expect({ ...localStorage }).toEqual({ [THEME_KEY]: "dark" });
  });

  it("never replaces a RomM entry with a saved one", () => {
    start({ [THEME_KEY]: "light" });

    expect(localStorage.getItem(THEME_KEY)).toBe("dark");
  });

  it("restores RomM's entries before its settings hear of a clear", () => {
    const listener = vi.fn();
    window.addEventListener("storage", listener);
    const { read } = start({ level: "3" });

    clearedByGame();
    window.removeEventListener("storage", listener);

    expect(localStorage.getItem(THEME_KEY)).toBe("dark");
    expect(read()).toEqual({});
    expect(listener).not.toHaveBeenCalled();
  });

  it("clears what a closed tab left, so the next game doesn't see it", () => {
    start({ level: "3" });
    const leftBehind = { ...localStorage };
    session?.end();
    for (const [key, value] of Object.entries(leftBehind)) {
      localStorage.setItem(key, value);
    }

    const { read } = start();

    expect(localStorage.getItem("level")).toBeNull();
    expect(read()).toEqual({});
  });
});

describe("a storage save", () => {
  it("survives a round trip", () => {
    const storage = { level: "3", name: "Zoë" };
    expect(decodeHtml5Storage(encodeHtml5Storage(storage))).toEqual(storage);
  });

  it.each(["not json", "[1]", "null"])("reads %s as empty", (text) => {
    expect(decodeHtml5Storage(new TextEncoder().encode(text))).toEqual({});
  });

  it("drops entries that are not strings", () => {
    const bytes = new TextEncoder().encode('{"a":"1","b":2}');
    expect(decodeHtml5Storage(bytes)).toEqual({ a: "1" });
  });
});
