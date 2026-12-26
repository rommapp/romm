// Drives Parchment, the interactive fiction player, inside a same-origin frame.
// Parchment keeps its files in localStorage, under keys prefixed with an ID we choose.
import type { ParchmentStory } from "@/app/games/_rom/players/_parchment/parchmentStory";
import type { PlayerSaveFile } from "@/app/play/saveSync";
import { bytesEqual } from "@/app/play/saveSync/hash";

const ASSETS = "/assets/parchment/web";
const FONTS = "/assets/parchment/fonts";
// Parchment names a story's folder after its file, which is always `story`.
const STORY_DIR = "/usr/story/";
// Transcripts and folder markers. Anything else is synced, because a save named
// `Chapter 1.5` gets no save extension from Parchment.
const UNSYNCED_FILE = /(\.txt|\/\.dir)$/i;

interface ParchmentDialog {
  init(options: object): Promise<void>;
  read(path: string): Promise<Uint8Array | null>;
  write(files: Record<string, Uint8Array>): Promise<void>;
  delete(path: string): Promise<void>;
}

interface ParchmentLauncher {
  options: { Dialog: ParchmentDialog };
  load_uploaded_file(file: File): Promise<void>;
}

/** The parts of the frame's window that the player uses. */
export interface ParchmentWindow {
  File: typeof File;
  localStorage: Pick<Storage, "getItem">;
  parchment?: ParchmentLauncher;
  jQuery?: (ready: () => void) => void;
}

/** The part of a save that Parchment stores. */
type SaveContent = Pick<PlayerSaveFile, "slot" | "bytes">;

export interface ParchmentPlayer {
  /** The save files Parchment holds for the game. */
  readSaves(): Promise<PlayerSaveFile[]>;
  /** Make Parchment hold exactly `saves`. */
  restoreSaves(saves: SaveContent[]): Promise<void>;
  /** Start the story. */
  play(story: ParchmentStory): Promise<void>;
}

/** The prefix of a game's files, different for each RomM user of this browser. */
export function parchmentStorageId(romId: number, userId: number): string {
  return `romm-parchment-${romId}-${userId}`;
}

// The page shares RomM's origin, so nothing a story shows may run as a script or
// reach another address. Images and sounds inside a story are shown as blobs.
function contentPolicy(nonce: string): string {
  const assets = `${location.origin}${ASSETS}/`;
  return [
    "default-src 'none'",
    `script-src 'nonce-${nonce}' ${assets} 'wasm-unsafe-eval'`,
    `connect-src ${assets}`,
    `style-src ${assets} 'unsafe-inline'`,
    `font-src ${location.origin}${FONTS}/`,
    `img-src ${assets} blob:`,
    "media-src blob:",
    "form-action 'none'",
    "base-uri 'none'",
  ].join("; ");
}

/** The page the frame shows. Parchment waits in it until `play` is called. */
export function parchmentDocument(storageId: string, dark: boolean): string {
  const options = JSON.stringify({
    auto_launch: 0,
    dialog_localStorage_id: storageId,
    play_in_iframe: 1,
    use_proxy: 0,
  });
  const nonce = crypto.getRandomValues(new Uint32Array(4)).join("");
  // Parchment fills the empty panes. Its light theme sets no page color, and its
  // warning that saves live only in this browser is wrong here, since they sync.
  return `<!doctype html>
<html data-theme="${dark ? "dark" : "light"}">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${contentPolicy(nonce)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="${ASSETS}/web.css">
<style>
html { --glkote-page-bg: #fff }
#storage_warning { display: none }
/* Rename loses the content in this build, and sync brings a deleted file back. */
.filelistitem .actions button:nth-child(n + 2) { display: none }
</style>
<script nonce="${nonce}">window.parchment_options = ${options}</script>
<script src="${ASSETS}/jquery.min.js"></script>
<script src="${ASSETS}/web.js" type="module"></script>
</head>
<body>
<div id="gameport">
<div id="windowport"></div>
<div id="loadingpane" style="display:none"><img src="${ASSETS}/waiting.gif" alt=""></div>
<div id="errorpane" style="display:none"><div id="errorcontent"></div></div>
</div>
</body>
</html>`;
}

function slotOf(path: string): string {
  return path.startsWith(STORY_DIR) ? path.slice(STORY_DIR.length) : path;
}

// A file saved in another folder keeps its full path as its slot.
function pathOf(slot: string): string {
  return slot.startsWith("/") ? slot : `${STORY_DIR}${slot}`;
}

/** Take control of the Parchment page loaded in `frame`. */
export async function openParchment(
  frame: ParchmentWindow,
  storageId: string,
): Promise<ParchmentPlayer> {
  // Parchment starts in a jQuery ready callback, which can run after the frame's
  // load event. A callback queued here runs after it.
  await new Promise<void>((resolve) =>
    frame.jQuery ? frame.jQuery(resolve) : resolve(),
  );
  const launcher = frame.parchment;
  if (!launcher) throw new Error("Parchment did not load");
  const dialog = launcher.options.Dialog;
  await dialog.init(launcher.options);

  // Reading a save unpacks it, so each one is cached until its modified time changes.
  const unpackedSaves = new Map<string, PlayerSaveFile>();

  function modifiedTimes(): Record<string, { mtime: number }> {
    const metadata = frame.localStorage.getItem(`${storageId}-dialog_metadata`);
    return metadata ? JSON.parse(metadata) : {};
  }

  async function readSaves(): Promise<PlayerSaveFile[]> {
    const saves: PlayerSaveFile[] = [];
    for (const [path, { mtime }] of Object.entries(modifiedTimes())) {
      if (UNSYNCED_FILE.test(path)) continue;
      let save = unpackedSaves.get(path);
      if (save?.updatedAt !== mtime) {
        const bytes = await dialog.read(path);
        if (!bytes) continue;
        save = {
          slot: slotOf(path),
          fileName: path.slice(path.lastIndexOf("/") + 1),
          // Copied, since memory from the frame is lost when the frame is removed.
          bytes: new Uint8Array(bytes),
          updatedAt: mtime,
        };
        unpackedSaves.set(path, save);
      }
      saves.push(save);
    }
    return saves;
  }

  async function restoreSaves(saves: SaveContent[]) {
    const held = new Map(
      (await readSaves()).map((save) => [save.slot, save.bytes]),
    );
    const kept = new Set(saves.map((save) => save.slot));
    for (const slot of held.keys()) {
      if (!kept.has(slot)) await dialog.delete(pathOf(slot));
    }
    const stale = saves.filter(
      (save) => !bytesEqual(held.get(save.slot) ?? null, save.bytes),
    );
    if (stale.length === 0) return;
    await dialog.write(
      Object.fromEntries(stale.map((save) => [pathOf(save.slot), save.bytes])),
    );
  }

  return {
    readSaves,
    restoreSaves,
    play: ({ fileName, bytes }) =>
      launcher.load_uploaded_file(
        new frame.File([bytes as BlobPart], fileName),
      ),
  };
}
