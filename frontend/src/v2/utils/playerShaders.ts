import type { EjsShaderPreset } from "@/__generated__";
import configApi from "@/services/api/config";

declare global {
  interface Window {
    EJS_shaders?: Record<string, EjsShaderPreset>;
  }
}

/** Fetches the custom shader presets for EmulatorJS, whose loader reads them from the window. */
export async function loadEmulatorJSShaders(): Promise<void> {
  try {
    const { data } = await configApi.getShaders();
    window.EJS_shaders = data;
  } catch (error) {
    console.warn("[Play] Custom shaders failed to load", error);
    window.EJS_shaders = {};
  }
}

/** Clears the custom EmulatorJS shaders from the global window. */
export function clearEmulatorJSShaders(): void {
  window.EJS_shaders = {};
}
