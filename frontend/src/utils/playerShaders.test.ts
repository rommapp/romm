import { afterEach, describe, expect, it, vi } from "vitest";
import configApi from "@/services/api/config";
import { loadEmulatorJSShaders } from "./playerShaders";

vi.mock("@/services/api/config", () => ({
  default: { getShaders: vi.fn() },
}));

const preset = {
  shader: { type: "text" as const, value: "shaders = 0\n" },
  resources: [],
};

describe("loadEmulatorJSShaders", () => {
  afterEach(() => {
    vi.mocked(configApi.getShaders).mockReset();
    vi.restoreAllMocks();
    window.EJS_shaders = {};
  });

  it("puts the fetched presets on the window", async () => {
    vi.mocked(configApi.getShaders).mockResolvedValue({
      data: { "crt/crt-geom.glslp": preset },
    } as unknown as Awaited<ReturnType<typeof configApi.getShaders>>);

    await loadEmulatorJSShaders();

    expect(window.EJS_shaders).toEqual({ "crt/crt-geom.glslp": preset });
  });

  it("falls back to no presets when the request fails", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.mocked(configApi.getShaders).mockRejectedValue(new Error("401"));
    window.EJS_shaders = { "stale.glslp": preset };

    await loadEmulatorJSShaders();

    expect(window.EJS_shaders).toEqual({});
  });
});
