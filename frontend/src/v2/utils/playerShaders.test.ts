import { afterEach, describe, expect, it, vi } from "vitest";
import configApi from "@/services/api/config";
import { clearEmulatorJSShaders, loadEmulatorJSShaders } from "./playerShaders";

vi.mock("@/services/api/config", () => ({
  default: { getShaders: vi.fn() },
}));

const preset = {
  shader: { type: "text" as const, value: "shaders = 0\n" },
  resources: [],
};

describe("playerShaders", () => {
  afterEach(() => {
    vi.mocked(configApi.getShaders).mockReset();
    vi.restoreAllMocks();
    delete window.EJS_shaders;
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

    await loadEmulatorJSShaders();

    expect(window.EJS_shaders).toEqual({});
  });

  it("clears the presets", () => {
    window.EJS_shaders = { "a.glslp": preset };

    clearEmulatorJSShaders();

    expect(window.EJS_shaders).toEqual({});
  });
});
