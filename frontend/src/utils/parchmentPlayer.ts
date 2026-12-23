// Drives Parchment, the interactive fiction player, inside a same-origin frame.
// It keeps files in localStorage, under paths prefixed with an ID we choose.
import type { ParchmentStory } from "@/utils/parchmentStory";
import type { PlayerSaveFile } from "@/utils/saveSync";
import { bytesEqual } from "@/utils/saveSync/hash";

const ASSETS = "/assets/parchment/web";
// Parchment names a story's folder after its file, which is always `story`.
const STORY_DIR = "/usr/story/";
// `.glkdata` is what a game writes by itself, such as unlocked achievements.
const SAVE_FILE = /\.(glksave|sav|glkdata)$/i;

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

/** What the player uses of the frame's window. */
export interface ParchmentWindow {
  File: typeof File;
  localStorage: Pick<Storage, "getItem">;
  parchment?: ParchmentLauncher;
  jQuery?: (ready: () => void) => void;
}

export interface ParchmentPlayer {
  /** The save files Parchment holds for the game. */
  readSaves(): Promise<PlayerSaveFile[]>;
  /** Make Parchment hold exactly `saves`. */
  restoreSaves(saves: { slot: string; bytes: Uint8Array }[]): Promise<void>;
  /** Start the story. */
  play(story: ParchmentStory): Promise<void>;
}

/** The prefix of a game's files, apart for each RomM user on this browser. */
export function parchmentStorageId(romId: number, userId: number): string {
  return `romm-parchment-${romId}-${userId}`;
}

/** The page the frame shows. Parchment waits in it until `play` is called. */
export function parchmentDocument(storageId: string, dark: boolean): string {
  const options = JSON.stringify({
    auto_launch: 0,
    dialog_localStorage_id: storageId,
    play_in_iframe: 1,
    use_proxy: 0,
  });
  // Parchment reads the viewport tag and fills the empty panes. Its light theme
  // sets no page color, and RomM syncs the saves it warns are only in this browser.
  return `<!doctype html>
<html data-theme="${dark ? "dark" : "light"}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="${ASSETS}/web.css">
<style>
html { --glkote-page-bg: #fff }
#storage_warning { display: none }
</style>
<script>window.parchment_options = ${options}</script>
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

// A file the player put in another folder keeps its full path as its slot.
function pathOf(slot: string): string {
  return slot.startsWith("/") ? slot : `${STORY_DIR}${slot}`;
}

/** Take control of the Parchment page loaded in `frame`. */
export async function openParchment(
  frame: ParchmentWindow,
  storageId: string,
): Promise<ParchmentPlayer> {
  // Parchment starts in a jQuery ready callback, which can run after the frame's
  // load event; one queued here runs behind it.
  await new Promise<void>((resolve) =>
    frame.jQuery ? frame.jQuery(resolve) : resolve(),
  );
  const launcher = frame.parchment;
  if (!launcher) throw new Error("Parchment did not load");
  const dialog = launcher.options.Dialog;
  await dialog.init(launcher.options);

  // Reading a file unpacks it, so an unchanged one is served from here.
  const read = new Map<string, PlayerSaveFile>();

  function modifiedTimes(): Record<string, { mtime: number }> {
    const metadata = frame.localStorage.getItem(`${storageId}-dialog_metadata`);
    return metadata ? JSON.parse(metadata) : {};
  }

  async function readSaves(): Promise<PlayerSaveFile[]> {
    const saves: PlayerSaveFile[] = [];
    for (const [path, { mtime }] of Object.entries(modifiedTimes())) {
      if (!SAVE_FILE.test(path)) continue;
      let save = read.get(path);
      if (save?.updatedAt !== mtime) {
        const bytes = await dialog.read(path);
        if (!bytes) continue;
        save = {
          slot: slotOf(path),
          fileName: path.slice(path.lastIndexOf("/") + 1),
          // Copied, since bytes from the frame die with it.
          bytes: new Uint8Array(bytes),
          updatedAt: mtime,
        };
        read.set(path, save);
      }
      saves.push(save);
    }
    return saves;
  }

  async function restoreSaves(saves: { slot: string; bytes: Uint8Array }[]) {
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
      launcher.load_uploaded_file(new frame.File([bytes], fileName)),
  };
}
