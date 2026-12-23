import { type UnzipFileInfo, unzipSync } from "fflate";
import type { DetailedRom } from "@/stores/roms";

const STORY_FILE =
  /\.(z[1-8]|zlb|zblorb|ulx|glb|gblorb|blb|blorb|hex|gam|t3)$/i;
const HUGO_FILE = /\.hex$/i;
// Far above any real story, so a crafted zip can't exhaust the tab's memory.
const MAX_STORY_BYTES = 256 * 1024 * 1024;

/** A story as Parchment takes it: the extension picks the interpreter. */
export interface ParchmentStory {
  /** Always `story`, so a renamed ROM keeps the folder its saves are in. */
  fileName: string;
  bytes: Uint8Array<ArrayBuffer>;
}

/**
 * Pick the story file to fetch, so the server sends it instead of zipping the folder.
 *
 * Returns:
 *   The file's ID in a list, or an empty list to fetch the ROM as it is.
 */
export function storyFileIds(rom: DetailedRom): number[] {
  const story = rom.files.find(
    (file) =>
      file.is_top_level &&
      !file.missing_from_fs &&
      STORY_FILE.test(file.file_name),
  );
  return story ? [story.id] : [];
}

function startsWith(bytes: Uint8Array, text: string, offset = 0): boolean {
  return [...text].every(
    (char, index) => bytes[offset + index] === char.charCodeAt(0),
  );
}

// Read from the content, since `.dat`, `.z1` and `.z6` are extensions
// Parchment does not map to an interpreter that can run them.
function storyExtension(name: string, bytes: Uint8Array): string | null {
  // A Hugo file has no signature, and its first byte can pass for a Z-code version.
  if (HUGO_FILE.test(name)) return "hex";
  if (startsWith(bytes, "Glul")) return "ulx";
  if (startsWith(bytes, "FORM") && startsWith(bytes, "IFRS", 8)) return "blorb";
  if (startsWith(bytes, "TADS2 bin")) return "gam";
  if (startsWith(bytes, "T3-image")) return "t3";
  const zcodeVersion = bytes[0] ?? 0;
  return zcodeVersion >= 1 && zcodeVersion <= 8 ? "z5" : null;
}

function toStory(name: string, bytes: Uint8Array): ParchmentStory | null {
  const extension = storyExtension(name, bytes);
  return extension
    ? { fileName: `story.${extension}`, bytes: new Uint8Array(bytes) }
    : null;
}

/** Unpack one entry, by position since a zip can repeat a name. */
function unzipEntry(zip: Uint8Array, position: number): Uint8Array | undefined {
  let index = 0;
  return Object.values(
    unzipSync(zip, { filter: () => index++ === position }),
  )[0];
}

/** The story in a downloaded file or zip, or null when it has none Parchment runs. */
export function readStory(
  name: string,
  bytes: Uint8Array,
): ParchmentStory | null {
  if (!startsWith(bytes, "PK\x03\x04")) return toStory(name, bytes);

  const entries: UnzipFileInfo[] = [];
  unzipSync(bytes, {
    filter: (entry) => {
      entries.push(entry);
      return false;
    },
  });
  for (const [position, entry] of entries.entries()) {
    if (!STORY_FILE.test(entry.name) || entry.originalSize > MAX_STORY_BYTES)
      continue;
    const unpacked = unzipEntry(bytes, position);
    const story = unpacked ? toStory(entry.name, unpacked) : null;
    if (story) return story;
  }
  return null;
}
