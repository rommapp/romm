import { afterEach, describe, expect, it, vi } from "vitest";
import type { EjsShaderPreset } from "@/__generated__";
import configApi from "@/services/api/config";
import {
  loadEmulatorJSShaders,
  writeShaderImagesAsBytes,
  type ShaderEmulator,
} from "./playerShaders";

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

describe("writeShaderImagesAsBytes", () => {
  // Mirrors EmulatorJS: base64 resources are decoded to a string first.
  function emulatorWith(
    shaders: Record<string, EjsShaderPreset>,
    where: "shaders" | "config" = "shaders",
  ) {
    const written = new Map<string, string | Uint8Array>();
    const emulator: ShaderEmulator = {
      Module: {
        FS: { writeFile: (path, data) => void written.set(path, data) },
      },
      ...(where === "shaders" ? { shaders } : { config: { shaders } }),
      enableShader(name) {
        const entry = (this.shaders ?? this.config?.shaders)?.[name];
        if (typeof entry !== "object") return;
        for (const r of entry.resources) {
          const data = r.type === "base64" ? atob(r.value) : r.value;
          this.Module!.FS!.writeFile(`/shader/${r.name}`, data);
        }
      },
    };
    return { emulator, written };
  }

  const png = Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0xff]);
  const lutPreset = {
    ...preset,
    resources: [
      { name: "r0-pass.glsl", type: "text" as const, value: "void main() {}" },
      {
        name: "r1-lut.png",
        type: "base64" as const,
        value: btoa(String.fromCharCode(...png)),
      },
    ],
  };

  it("writes base64 resources as bytes and text resources unchanged", () => {
    const { emulator, written } = emulatorWith({ "crt/lut.glslp": lutPreset });
    writeShaderImagesAsBytes(emulator);

    emulator.enableShader("crt/lut.glslp");

    expect(written.get("/shader/r1-lut.png")).toEqual(png);
    expect(written.get("/shader/r0-pass.glsl")).toBe("void main() {}");
  });

  it("restores the filesystem's own writeFile afterwards", () => {
    const { emulator } = emulatorWith({ "crt/lut.glslp": lutPreset });
    const writeFile = emulator.Module!.FS!.writeFile;
    writeShaderImagesAsBytes(emulator);

    emulator.enableShader("crt/lut.glslp");

    expect(emulator.Module!.FS!.writeFile).toBe(writeFile);
  });

  it("reads presets from config.shaders on 4.2.3", () => {
    const { emulator, written } = emulatorWith(
      { "crt/lut.glslp": lutPreset },
      "config",
    );
    writeShaderImagesAsBytes(emulator);

    emulator.enableShader("crt/lut.glslp");

    expect(written.get("/shader/r1-lut.png")).toEqual(png);
  });
});
