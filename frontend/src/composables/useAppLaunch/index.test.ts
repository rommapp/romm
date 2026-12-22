import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { appPlayLink } from "./index";

const KEY = "settings.appLaunch";

// `enabled` reads localStorage once, at import.
async function loadFresh() {
  vi.resetModules();
  const { useAppLaunch } = await import("./index");
  return useAppLaunch();
}

beforeEach(() => localStorage.clear());
afterEach(() => localStorage.clear());

describe("useAppLaunch", () => {
  it("is off until the user opts in", async () => {
    expect((await loadFresh()).enabled.value).toBe(false);
  });

  it("remembers the choice in this browser", async () => {
    const { enabled } = await loadFresh();
    enabled.value = true;
    await nextTick();
    expect(localStorage.getItem(KEY)).toBe("true");
    expect((await loadFresh()).enabled.value).toBe(true);
  });
});

describe("appPlayLink", () => {
  it("names the rom alone when no save is picked", () => {
    expect(appPlayLink(123)).toBe("romm://play/123");
    expect(appPlayLink(123, null)).toBe("romm://play/123");
  });

  it("carries the picked save", () => {
    expect(appPlayLink(123, 456)).toBe("romm://play/123?save_id=456");
  });
});
