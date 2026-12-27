// What js-dos keeps in the browser. The app reads and writes it under RomM's
// origin, since the frame js-dos runs in has none of that storage.
import { userStorage } from "@/composables/useUserLocalStorage";
import { AUTOSAVE_SLOT } from "@/services/api/save";
import type { PlayerSaveFile } from "@/utils/saveSync";

async function storageDir(
  path: string[],
  create = false,
): Promise<FileSystemDirectoryHandle> {
  let dir = await navigator.storage.getDirectory();
  for (const name of ["jsdos", ...path]) {
    dir = await dir.getDirectoryHandle(name, { create });
  }
  return dir;
}

// ---------- Saves from before they synced ----------
const SAVES_DIR = ["saves"];

/** The key of a game's saves. js-dos itself would share them between accounts,
 *  hence the user in it. */
export function jsDosChangesKey(userId: number, romId: number): string {
  return `romm-user-${userId}-rom-${romId}.changes`;
}

export async function readLegacyChanges(
  key: string,
  fileName: string,
): Promise<PlayerSaveFile[]> {
  try {
    const handle = await (await storageDir(SAVES_DIR)).getFileHandle(key);
    const file = await handle.getFile();
    return [
      {
        slot: AUTOSAVE_SLOT,
        fileName,
        bytes: new Uint8Array(await file.arrayBuffer()),
        updatedAt: file.lastModified,
      },
    ];
  } catch {
    return [];
  }
}

/** Drop a game's old browser save: once it is in the synced copy, loading it again
 *  would only overwrite newer progress. */
export async function forgetLegacyChanges(key: string) {
  try {
    await (await storageDir(SAVES_DIR)).removeEntry(key);
  } catch {
    // Nothing was kept there.
  }
}

// ---------- Bundles ----------
const BUNDLES_DIR = ["caches", "bundles"];

export interface BundleDownload {
  status: number;
  /** Size in bytes, or 0 when the server does not say. */
  size: number;
  /** The next bytes, or null at the end. */
  read: () => Promise<Uint8Array | null>;
}

// js-dos's own name for a cached bundle, so the ones it stored are still found.
function bundleFileName(url: string): string {
  return url.replace(/[^a-zA-Z0-9._-]/g, "_").slice(0, 200);
}

async function cachedBundle(url: string): Promise<File | null> {
  try {
    const dir = await storageDir(BUNDLES_DIR);
    const file = await (await dir.getFileHandle(bundleFileName(url))).getFile();
    // An interrupted download leaves an empty file behind.
    return file.size > 0 ? file : null;
  } catch {
    return null;
  }
}

async function bundleWriter(
  url: string,
): Promise<FileSystemWritableFileStream | null> {
  try {
    const dir = await storageDir(BUNDLES_DIR, true);
    const file = await dir.getFileHandle(bundleFileName(url), { create: true });
    return await file.createWritable();
  } catch {
    return null;
  }
}

/** Open a game's bundle: the browser's copy, or else a download that becomes it. */
export async function openBundle(url: string): Promise<BundleDownload> {
  const cached = await cachedBundle(url);
  if (cached) {
    const reader = cached.stream().getReader();
    return {
      status: 200,
      size: cached.size,
      read: async () => (await reader.read()).value ?? null,
    };
  }

  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok || !response.body) {
    return {
      status: response.status,
      size: 0,
      read: () => Promise.resolve(null),
    };
  }

  const reader = response.body.getReader();
  let copy = await bundleWriter(url);

  // A full disk costs the copy, never the game.
  async function keep(chunk: Uint8Array<ArrayBuffer> | undefined) {
    try {
      if (chunk) await copy?.write(chunk);
      else await copy?.close();
    } catch {
      void copy?.abort().catch(() => undefined);
      copy = null;
    }
  }

  return {
    status: response.status,
    size: Number(response.headers.get("Content-Length")),
    read: async () => {
      const { value } = await reader.read();
      await keep(value);
      return value ?? null;
    },
  };
}

// ---------- Settings ----------
const SETTINGS_PREFIX = "jsdos.8.";
/** What a player can change in js-dos's settings, and js-dos keeps. */
const SETTINGS = [
  "imageRendering",
  "mirroredControls",
  "mouse_sensitivity",
  "renderAspect",
  "scaleControls",
  "theme",
  "volume",
].map((name) => SETTINGS_PREFIX + name);

export function readJsDosSettings(): Record<string, string> {
  try {
    return Object.fromEntries(
      SETTINGS.flatMap((key) => {
        const value = userStorage.getItem(key);
        return value === null ? [] : [[key, value]];
      }),
    );
  } catch {
    return {};
  }
}

export function writeJsDosSetting(key: string, value: string) {
  if (!SETTINGS.includes(key)) return;
  try {
    userStorage.setItem(key, value);
  } catch {
    // Storage is denied or full; the setting lasts for this game.
  }
}
