import type { NetcoreFactory } from "./rollback/core";

const CORES_PATH = "/assets/netcores";

/** Cores that no commercial game has been tested on yet. */
export const EXPERIMENTAL_CORES: ReadonlySet<string> = new Set([
  "genesis_plus_gx",
  "mednafen_pce",
  "mupen64plus_next",
  "snes9x",
]);

export const MAX_PLAYERS = 4;
/** Cores that read only the two ports of the console, not a multitap. */
const TWO_PLAYER_CORES: ReadonlySet<string> = new Set([
  "genesis_plus_gx",
  "snes9x",
]);

export function maxPlayersFor(core: string | null): number {
  return core && TWO_PLAYER_CORES.has(core) ? 2 : MAX_PLAYERS;
}

/** A core build as `netcores/build.py` describes it. */
interface CoreManifest {
  core: string;
  /** SHA-256 of the wasm; two players stay in step only on the same one. */
  build: string;
  /** Options the build was tested with, which its states rely on. */
  options: Record<string, string>;
}

export interface LoadedCore extends CoreManifest {
  factory: NetcoreFactory;
  wasmBinary: ArrayBuffer;
}

async function fetchCoreFile(name: string, init?: RequestInit) {
  const response = await fetch(`${CORES_PATH}/${name}`, init);
  if (!response.ok) throw new Error(`${name} answered ${response.status}`);
  return response;
}

/** Fetches a core. The build in the URL keeps the browser from using a stale cached file. */
export async function loadCore(core: string): Promise<LoadedCore> {
  const manifest = await fetchCoreFile(`${core}.json`, { cache: "no-cache" });
  const { build, options } = (await manifest.json()) as CoreManifest;
  const [wasm, script] = await Promise.all([
    fetchCoreFile(`${core}.wasm?v=${build}`),
    import(
      /* @vite-ignore */ `${CORES_PATH}/${core}.mjs?v=${build}`
    ) as Promise<{ default: NetcoreFactory }>,
  ]);
  return {
    core,
    build,
    options,
    factory: script.default,
    wasmBinary: await wasm.arrayBuffer(),
  };
}
