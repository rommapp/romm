// PPSSPP keeps no SRAM, so EmulatorJS' save file never exists for it: the
// game writes folders on a memory stick rooted at RetroArch's save directory.
import { unzipSync, zipSync, type Zippable } from "fflate";
import type { SaveTargetLayout } from "@/__generated__";
import { bytesEqual } from "@/app/utils/saveSync/hash";

const SAVEDATA_DIR = "PSP/SAVEDATA";
// The savefile_directory EmulatorJS uses when a core names no save file.
const DEFAULT_SAVE_DIR = "/data/saves";
// The periodic save sync compares bytes, so packing the same files must not
// stamp them with the time of the read.
const ENTRY_MTIME = new Date(1980, 0, 1);

/** The slice of Emscripten's FS the memory stick is read and written through. */
export interface EmscriptenFS {
  analyzePath(path: string): { exists: boolean };
  readdir(path: string): string[];
  stat(path: string): { mode: number; size: number; mtime: Date | number };
  isDir(mode: number): boolean;
  readFile(path: string): Uint8Array;
  writeFile(path: string, data: Uint8Array): void;
  mkdir(path: string): void;
  unlink(path: string): void;
  rmdir(path: string): void;
}

/** A game's save folders as one archive of `<folder>/<file>` entries. */
export interface PpssppSaves {
  read(): Uint8Array | null;
  /**
   * Writes an archive's folders onto the stick; true when any file changed.
   * Throws when the archive holds no save folder.
   */
  write(archive: Uint8Array): boolean;
}

type SaveFiles = Map<string, Uint8Array>;

function children(FS: EmscriptenFS, dir: string): string[] {
  if (!FS.analyzePath(dir).exists) return [];
  return FS.readdir(dir)
    .filter((name) => name !== "." && name !== "..")
    .sort();
}

function isDir(FS: EmscriptenFS, path: string): boolean {
  return FS.isDir(FS.stat(path).mode);
}

/** Visits every file under `dir`, with its path below `relative`. */
function walk(
  FS: EmscriptenFS,
  dir: string,
  relative: string,
  visit: (
    relative: string,
    path: string,
    stat: ReturnType<EmscriptenFS["stat"]>,
  ) => void,
) {
  for (const name of children(FS, dir)) {
    const path = `${dir}/${name}`;
    const key = `${relative}/${name}`;
    const stat = FS.stat(path);
    if (FS.isDir(stat.mode)) walk(FS, path, key, visit);
    else visit(key, path, stat);
  }
}

function removeTree(FS: EmscriptenFS, path: string) {
  for (const name of children(FS, path)) {
    const child = `${path}/${name}`;
    if (isDir(FS, child)) removeTree(FS, child);
    else FS.unlink(child);
  }
  FS.rmdir(path);
}

export function mkdirs(
  FS: Pick<EmscriptenFS, "analyzePath" | "mkdir">,
  path: string,
) {
  let current = "";
  for (const segment of path.split("/")) {
    if (!segment) continue;
    current += `/${segment}`;
    if (!FS.analyzePath(current).exists) FS.mkdir(current);
  }
}

// An archive zipped from a whole stick keeps its folders under this path.
const STICK_PATH = /^(?:PSP\/)?SAVEDATA\//i;

// Entries are written under the stick, so only plain relative paths inside a
// save folder are kept.
function saveFolderEntry(name: string): string | null {
  const relative = name.replace(STICK_PATH, "");
  const segments = relative.split("/");
  const safe =
    segments.length >= 2 &&
    segments.every((segment) => segment && segment !== "." && segment !== "..");
  return safe ? relative : null;
}

function sameFiles(a: SaveFiles, b: SaveFiles): boolean {
  if (a.size !== b.size) return false;
  for (const [name, bytes] of a) {
    if (!bytesEqual(bytes, b.get(name) ?? null)) return false;
  }
  return true;
}

/**
 * Reads and writes the folders this game owns on a stick every game shares: those
 * matching the rom's save target, else those restored or changed while it ran.
 */
export function createPpssppSaves(
  FS: EmscriptenFS,
  root: string,
  folderPrefix: string | null,
): PpssppSaves {
  const owned = new Set<string>();
  const seen = new Map<string, string>();
  const prefix = folderPrefix?.toUpperCase() || null;
  const isTarget = (folder: string) =>
    !!prefix && folder.toUpperCase().startsWith(prefix);

  const folders = () =>
    children(FS, root).filter((name) => isDir(FS, `${root}/${name}`));
  const signature = (folder: string) => {
    const parts: string[] = [];
    walk(FS, `${root}/${folder}`, "", (relative, _path, { size, mtime }) => {
      parts.push(`${relative}:${size}:${Number(mtime)}`);
    });
    return parts.join("|");
  };
  const filesOf = (names: Iterable<string>): SaveFiles => {
    const files: SaveFiles = new Map();
    for (const folder of [...names].sort()) {
      walk(FS, `${root}/${folder}`, folder, (key, path) =>
        files.set(key, FS.readFile(path)),
      );
    }
    return files;
  };

  for (const folder of folders()) {
    seen.set(folder, signature(folder));
    if (isTarget(folder)) owned.add(folder);
  }

  return {
    read() {
      for (const folder of folders()) {
        if (owned.has(folder)) continue;
        const current = signature(folder);
        if (seen.get(folder) !== current) owned.add(folder);
        seen.set(folder, current);
      }
      // Games also write shared folders under other ids, which clients that
      // check the save target refuse as another game's save.
      const files = filesOf(prefix ? [...owned].filter(isTarget) : owned);
      if (!files.size) return null;
      const entries: Zippable = {};
      for (const [name, bytes] of files) {
        // Saves are mostly encrypted, so deflating them gains little per tick.
        entries[name] = [bytes, { level: 0, mtime: ENTRY_MTIME }];
      }
      return zipSync(entries);
    },

    write(archive) {
      const incoming: SaveFiles = new Map();
      for (const [name, bytes] of Object.entries(unzipSync(archive))) {
        const entry = saveFolderEntry(name);
        if (entry) incoming.set(entry, bytes);
      }
      // A save that restores nothing must not count as loaded, or the next
      // save sync would upload the stick over it.
      if (!incoming.size) {
        throw new Error("The PSP save is not an archive of save folders");
      }
      const restored = new Set(
        [...incoming.keys()].map((name) => name.split("/")[0]!),
      );
      const previous = filesOf(restored);

      for (const folder of restored) {
        const path = `${root}/${folder}`;
        if (FS.analyzePath(path).exists) removeTree(FS, path);
      }
      for (const [name, bytes] of incoming) {
        const path = `${root}/${name}`;
        mkdirs(FS, path.slice(0, path.lastIndexOf("/")));
        FS.writeFile(path, bytes);
      }
      // The restored save is the game's whole progress. Folders it lacks stay
      // on the stick, but stay out of the archive until the game writes them.
      owned.clear();
      for (const folder of folders()) seen.set(folder, signature(folder));
      for (const folder of restored) owned.add(folder);
      return !sameFiles(previous, incoming);
    },
  };
}

const adapted = new WeakMap<object, PpssppSaves>();

/** The PPSSPP save folders behind a game manager, if it runs that core. */
export function ppssppSavesOf(gameManager: object | null | undefined) {
  return gameManager ? adapted.get(gameManager) : undefined;
}

/**
 * Points a PPSSPP game manager's save file at the game's save folders, so SRAM
 * reads and the `saveSaveFiles` tick both get those folders as one archive.
 */
export function adaptPpssppSaves(
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  emulator: any,
  rom: {
    save_target: string | null;
    save_target_layout: SaveTargetLayout | null;
  },
) {
  const gameManager = emulator?.gameManager;
  if (emulator?.getCore?.() !== "ppsspp" || !gameManager) return;
  if (adapted.has(gameManager)) return;
  const savePath: string = gameManager.getSaveFilePath() || "";
  const saveDir = savePath.includes("/")
    ? savePath.slice(0, savePath.lastIndexOf("/"))
    : DEFAULT_SAVE_DIR;
  const folderPrefix =
    rom.save_target_layout === "folder-prefix" ? rom.save_target : null;
  const saves = createPpssppSaves(
    gameManager.FS,
    `${saveDir}/${SAVEDATA_DIR}`,
    folderPrefix,
  );
  adapted.set(gameManager, saves);
  gameManager.getSaveFile = () => saves.read();
}
