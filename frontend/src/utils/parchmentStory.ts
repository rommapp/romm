import { type UnzipFileInfo, unzipSync } from "fflate";
import type { DetailedRom } from "@/stores/roms";

const STORY_FILE =
  /\.(z[1-8]|zlb|zblorb|ulx|glb|gblorb|blb|blorb|hex|gam|t3)$/i;
const HUGO_FILE = /\.hex$/i;
// Often only the pictures or sounds of the story file beside it.
const GENERIC_BLORB_FILE = /\.(blb|blorb)$/i;
// Far above any real story, so a crafted zip can't exhaust the tab's memory.
const MAX_STORY_BYTES = 256 * 1024 * 1024;
// Finding each one rescans the zip.
const MAX_ZIP_CANDIDATES = 50;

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
  const stories = rom.files.filter(
    (file) =>
      file.is_top_level &&
      !file.missing_from_fs &&
      STORY_FILE.test(file.file_name),
  );
  const story =
    stories.find((file) => !GENERIC_BLORB_FILE.test(file.file_name)) ??
    stories[0];
  return story ? [story.id] : [];
}

function startsWith(bytes: Uint8Array, text: string, offset = 0): boolean {
  return [...text].every(
    (char, index) => bytes[offset + index] === char.charCodeAt(0),
  );
}

/** Whether a Blorb's resource index lists a story, which Parchment runs as Z-code or Glulx. */
function blorbHasStory(bytes: Uint8Array): boolean {
  if (bytes.length < 24 || !startsWith(bytes, "RIdx", 12)) return false;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const end = Math.min(24 + view.getUint32(20) * 12, bytes.length - 11);
  for (let entry = 24; entry < end; entry += 12) {
    if (!startsWith(bytes, "Exec", entry) || view.getUint32(entry + 4) !== 0)
      continue;
    const chunk = view.getUint32(entry + 8);
    return startsWith(bytes, "ZCOD", chunk) || startsWith(bytes, "GLUL", chunk);
  }
  return false;
}

// Read from the content, since `.dat`, `.z1` and `.z6` are extensions
// Parchment does not map to an interpreter that can run them.
function storyExtension(name: string, bytes: Uint8Array): string | null {
  // A Hugo file has no signature, and its first byte can pass for a Z-code version.
  if (HUGO_FILE.test(name)) return "hex";
  if (startsWith(bytes, "Glul")) return "ulx";
  if (startsWith(bytes, "FORM") && startsWith(bytes, "IFRS", 8))
    return blorbHasStory(bytes) ? "blorb" : null;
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
  const candidates = [...entries.entries()].filter(
    ([, entry]) =>
      STORY_FILE.test(entry.name) && entry.originalSize <= MAX_STORY_BYTES,
  );
  for (const [position, entry] of candidates.slice(0, MAX_ZIP_CANDIDATES)) {
    const unpacked = unzipEntry(bytes, position);
    const story = unpacked ? toStory(entry.name, unpacked) : null;
    if (story) return story;
  }
  return null;
}
