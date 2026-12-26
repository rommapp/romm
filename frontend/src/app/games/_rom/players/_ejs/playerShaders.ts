import type { EjsShaderPreset } from "@/__generated__";
import { fromBase64 } from "@/app/games/_rom/players/shared/ruffleSaves";
import configApi from "@/app/services/api/config";

type ShaderFs = {
  writeFile: (
    path: string,
    data: string | Uint8Array,
    ...rest: unknown[]
  ) => void;
};

export type ShaderEmulator = {
  Module?: { FS?: ShaderFs };
  shaders?: Record<string, EjsShaderPreset | string>;
  config?: { shaders?: Record<string, EjsShaderPreset | string> };
  enableShader: (name: string) => void;
};

/** Fetches the custom shader presets for EmulatorJS, whose loader reads them from the window. */
export async function loadEmulatorJSShaders(): Promise<void> {
  try {
    const { data } = await configApi.getShaders();
    window.EJS_shaders = data;
  } catch (error) {
    console.error("[Play] Custom shaders failed to load", error);
    window.EJS_shaders = {};
  }
}

// EmulatorJS (4.2.3 and nightly) decodes base64 resources to a string, which
// the virtual FS stores as UTF-8 and so corrupts every byte above 0x7f.
/** Writes the selected preset's base64 resources, such as lookup textures, as bytes. */
export function writeShaderImagesAsBytes(emulator: ShaderEmulator): void {
  const enableShader = emulator.enableShader;
  emulator.enableShader = function (this: ShaderEmulator, name: string) {
    const preset = (this.shaders ?? this.config?.shaders)?.[name];
    const fs = this.Module?.FS;
    const images = new Map<string, Uint8Array>();
    if (typeof preset === "object") {
      for (const resource of preset.resources) {
        const bytes = resource.type === "base64" && fromBase64(resource.value);
        if (bytes) images.set(`/shader/${resource.name}`, bytes);
      }
    }
    if (!fs || images.size === 0) return enableShader.call(this, name);

    const writeFile = fs.writeFile;
    fs.writeFile = (path, data, ...rest) =>
      writeFile.call(fs, path, images.get(path) ?? data, ...rest);
    try {
      return enableShader.call(this, name);
    } finally {
      fs.writeFile = writeFile;
    }
  };
}
