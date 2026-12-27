import { beforeEach, describe, expect, it, vi } from "vitest";
// Re-imported per case below, but the bases are the same strings either way.
import {
  CDN_BASE as CDN,
  LOCAL_BASE as LOCAL,
  RUNTIME_FILES,
} from "./jsDosRuntime";

const mocks = vi.hoisted(() => ({
  isJsResource: vi.fn(),
  fetch: vi.fn(),
}));

vi.mock("@/utils/scriptLoader", () => ({ isJsResource: mocks.isJsResource }));

// The loader is a module-level singleton, so each case starts from one that has
// never loaded.
async function loadFresh() {
  vi.resetModules();
  return import("./jsDosRuntime");
}

beforeEach(() => {
  mocks.isJsResource.mockResolvedValue(true);
  mocks.fetch.mockReset();
  mocks.fetch.mockImplementation((url: string) =>
    Promise.resolve(new Response(url)),
  );
  vi.stubGlobal("fetch", mocks.fetch);
});

describe("loadJsDosRuntime", () => {
  it("serves every file from the local assets when they are present", async () => {
    const { loadJsDosRuntime } = await loadFresh();

    const runtime = await loadJsDosRuntime();

    expect(Object.keys(runtime)).toEqual([...RUNTIME_FILES]);
    await expect(runtime["js-dos.js"].text()).resolves.toBe(
      `${LOCAL}/js-dos.js`,
    );
  });

  // Slim images and the Vite dev server ship no local copy, and both answer a
  // missing asset with 200 + index.html rather than a 404.
  it("falls back to the pinned CDN when the local path serves no JavaScript", async () => {
    mocks.isJsResource.mockResolvedValue(false);
    const { loadJsDosRuntime } = await loadFresh();

    const runtime = await loadJsDosRuntime();

    for (const path of RUNTIME_FILES) {
      await expect(runtime[path].text()).resolves.toBe(`${CDN}/${path}`);
    }
  });

  it("loads once however many views ask", async () => {
    const { loadJsDosRuntime } = await loadFresh();

    const [first, second] = await Promise.all([
      loadJsDosRuntime(),
      loadJsDosRuntime(),
    ]);
    await expect(loadJsDosRuntime()).resolves.toBe(first);

    expect(second).toBe(first);
    expect(mocks.fetch).toHaveBeenCalledTimes(RUNTIME_FILES.length);
  });

  it("lets a later view retry after a failed load", async () => {
    mocks.fetch.mockResolvedValueOnce(new Response(null, { status: 502 }));
    const { loadJsDosRuntime } = await loadFresh();

    await expect(loadJsDosRuntime()).rejects.toThrow("Failed loading");
    await expect(loadJsDosRuntime()).resolves.toHaveProperty("js-dos.js");
  });
});
