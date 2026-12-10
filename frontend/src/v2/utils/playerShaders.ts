// Helpers for managing custom EmulatorJS shaders and directory creation in Emscripten FS.

export interface ShaderFsLike {
  mkdir(path: string): void;
}

declare global {
  interface Window {
    EJS_shaders?: Record<string, string>;
  }
}

/** Ensures Emscripten virtual filesystem directories exist for nested shaders under /shader. */
export function ensureShaderDirectories(
  fs: ShaderFsLike | undefined | null,
  shaderPaths: readonly string[],
): void {
  if (!fs?.mkdir) return;
  try {
    fs.mkdir("/shader");
  } catch {
    // Root shader directory may already exist.
  }
  for (const path of shaderPaths) {
    const segments = path.split("/").slice(0, -1);
    let current = "/shader";
    for (const segment of segments) {
      if (!segment || segment === ".") continue;
      current += `/${segment}`;
      try {
        fs.mkdir(current);
      } catch {
        // Parent or directory may already exist.
      }
    }
  }
}

type ShaderSource = {
  config?: { shaders?: Record<string, string> };
  shaders?: Record<string, string>;
};

function ensureEmulatorShaderDirectories(
  fs: ShaderFsLike | undefined,
  ejs: ShaderSource | undefined,
) {
  const shaders = ejs?.config?.shaders || ejs?.shaders || window.EJS_shaders;
  if (fs && shaders) ensureShaderDirectories(fs, Object.keys(shaders));
}

/** Hooks Module assignment and GameManager.initShaders to ensure /shader subdirectories exist. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function patchEmulatorJSShadersFs(emulator: any): void {
  let currentModule = emulator.Module;
  ensureEmulatorShaderDirectories(currentModule?.FS, emulator);

  Object.defineProperty(emulator, "Module", {
    configurable: true,
    enumerable: true,
    get: () => currentModule,
    set(mod: { FS?: ShaderFsLike } | undefined) {
      currentModule = mod;
      ensureEmulatorShaderDirectories(mod?.FS, emulator);
    },
  });

  const gameManager = emulator.gameManager;
  if (gameManager) {
    const originalInitShaders = gameManager.initShaders;
    gameManager.initShaders = function (this: unknown, ...args: unknown[]) {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const gm = this as any;
      ensureEmulatorShaderDirectories(gm?.FS, gm?.EJS);
      return originalInitShaders
        ? originalInitShaders.apply(this, args)
        : undefined;
    };
  }
}

/** Sets EmulatorJS custom shaders on the global window. */
export function setEmulatorJSShaders(shaders?: Record<string, string>): void {
  window.EJS_shaders = shaders || {};
}

/** Cleans up EmulatorJS custom shaders from the global window. */
export function clearEmulatorJSShaders(): void {
  window.EJS_shaders = {};
}
