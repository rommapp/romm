import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { appPlayLink } from "./useAppLaunch";

const KEY = "settings.appLaunch";

// `enabled` reads localStorage once, at import.
async function loadFresh() {
  vi.resetModules();
  const { useAppLaunch } = await import("./useAppLaunch");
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
  it("names the rom", () => {
    expect(appPlayLink(123)).toBe("romm://play/123");
  });
});
