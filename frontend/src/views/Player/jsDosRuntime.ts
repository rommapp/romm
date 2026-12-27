// The js-dos runtime. The frame the player runs in has an origin of its own, so
// the app loads these files and hands them over.
import { isJsResource } from "@/utils/scriptLoader";

export const LOCAL_BASE = "/assets/jsdos";
// Fallback for slim images and the dev server, pinned to the image's
// JSDOS_VERSION. jsDelivr sends the CORS headers the app needs to read it.
export const CDN_BASE = "https://cdn.jsdelivr.net/npm/js-dos@8.5.4/dist";

/** What the DOSBox-X backend loads, by its path under the base. */
export const RUNTIME_FILES = [
  "js-dos.css",
  "js-dos.js",
  "emulators/emulators.js",
  "emulators/wlibzip.js",
  "emulators/wlibzip.wasm",
  "emulators/wdosbox-x.js",
  "emulators/wdosbox-x.wasm",
] as const;

export type JsDosRuntime = Record<(typeof RUNTIME_FILES)[number], Blob>;

let pending: Promise<JsDosRuntime> | null = null;

/** Load the runtime once; a failed load is retried by the next call. */
export function loadJsDosRuntime(): Promise<JsDosRuntime> {
  pending ??= fetchRuntime().catch((error: unknown) => {
    pending = null;
    throw error;
  });
  return pending;
}

async function fetchFile(url: string): Promise<Blob> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`Failed loading ${url}`);
  return response.blob();
}

async function fetchRuntime(): Promise<JsDosRuntime> {
  const base = (await isJsResource(`${LOCAL_BASE}/js-dos.js`))
    ? LOCAL_BASE
    : CDN_BASE;
  const files = await Promise.all(
    RUNTIME_FILES.map(async (path) => [
      path,
      await fetchFile(`${base}/${path}`),
    ]),
  );
  return Object.fromEntries(files);
}
